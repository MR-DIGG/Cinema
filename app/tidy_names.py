"""What every film file should be called, and the renaming of it.  §23.

The reverse of `match_decisions.py`.  That one asks *which title is this file?*;
this asks *does this file's name match the title we already agreed?*  It is a
comparison rather than a match — no catalogue, no index, no scoring — which is
what makes it cheap and, more importantly, what makes it safe: every answer is
already in the library.

**Films only, and only the main copy.**  TV is a different problem — episode
numbering, season folders, a name shape with `S01E04` in it — and one renamer
pretending to do both would do neither well.  `file_role` other than ``main``
is skipped too, so an extras clip is never dragged along behind its feature.

**Three things stand between this and a lost library, and all three are here
rather than in the window.**

*Nothing is renamed that was not asked for by name.*  `rename()` takes the
rows, not a filter.

*Two files may not become one.*  A pair matched to one title both want the same
name; they are held back and never offered.  Every collision in the live
library is a real second copy — a 4K beside a 1080p, an extended cut beside a
theatrical — so this is an ordinary state and not an error.

*Every rename is written down before it happens.*  `local_rename` carries the
old path, the new path and a batch id, so `undo_batch()` is a real button and
not a promise.

**The database is updated in the same step as the disk.**  Scan would
eventually reconcile a rename as a move — identity is `file_id` over
`(root_id, rel_path)` and moves reconcile on `(size_bytes, mtime_ns)`, neither
of which a rename changes — but "eventually" is the whole problem: between the
rename and the next Scan, every still, every play and every resume points at a
path that is not there, for a file sitting right where it always was.
"""

from __future__ import annotations

import collections
import os
import re
import shutil
import sqlite3
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .local_data import schema as local_schema
from .local_data import store as local_store
from .local_data.match import filename as match_filename
from .local_data.match import parse as match_parse
from .local_data.match import versions as match_versions

#: Held back rather than offered.  Not in `CHANGE_ORDER`'s decidable classes
#: because it is a property of a pair of files, which no single name can see.
HELD = "two copies, one name"
#: Held back too, and listed above it: two files of one film at ONE
#: resolution.  A 4K beside a 1080p is a library's ordinary state; a 1080p
#: beside a 1080p is a second download nobody meant to keep, and a name is
#: the wrong thing to fix on a file that is about to go.  Decided per TITLE,
#: never per folder or per name: every live pair is an ``.mp4`` beside an
#: ``.mkv``, both already correctly named, which the name collision above —
#: one folder, one target — can never see.
#:
#: Named "two copies, one resolution" until 2026-11-30, when the 1080p-beside-
#: 720p pair joined it and the name stopped being true.  The finding is the
#: same in both shapes — a copy on disk that nobody needs — so it is one class
#: with one name, and the two shapes are told apart by `resolution_pair_role`.
DUPLICATE = "a surplus copy"
#: The two halves of a 1080p beside a 720p of one film (§23.4b).  The 1080p is
#: the copy worth keeping and the 720p is the surplus, so the window draws the
#: first in the caution hue and the second in the spare one.  A role,
#: not a second class: both rows are the same finding and sit in one list,
#: higher directly above lower.
HIGHER_COPY = "higher copy"
LOWER_COPY = "lower copy"
#: The one pair this reads — Ian's ask, exactly.  Deliberately NOT "any lower
#: copy beside any higher one": a 720p beside only a 4K, or an sd beside a
#: 1080p, is not flagged, because nobody asked for those — widening it is a
#: one-line change to this tuple's meaning, and should be asked for first.
RESOLUTION_PAIR = ("1080p", "720p")
#: Best first, for the sort that puts a pair's higher copy above its lower.
RESOLUTION_RANK = {"4k": 0, "1080p": 1, "720p": 2, "sd": 3}
#: Every film class that is drawn in the destructive hue and can never be
#: ticked.  The window and `rename()` ask this set, not either name.
FILM_HELD = frozenset({HELD, DUPLICATE})


@dataclass
class NameChange:
    """One film file whose name and whose title disagree."""
    file_id: int
    root_id: str = ""
    root_path: str = ""
    folder: str = ""                 # rel folder, "" at a root's top
    current_name: str = ""
    target_name: str = ""
    change_kind: str = ""
    title_text: str = ""
    year: int | None = None
    tconst: str = ""
    size_bytes: int | None = None
    resolution_class: str | None = None
    #: The other copy, by rel path because the pair may be in two folders —
    #: set only on a `DUPLICATE` row, and drawn on the meta line beside the
    #: current name, where a moved TV row says ``(in folder)``.
    twin_rel_path: str = ""
    #: `HIGHER_COPY` or `LOWER_COPY` on the two halves of a 1080p-beside-720p
    #: pair (§23.4b), and "" everywhere else — including a 1080p that also has
    #: a 1080p twin, which is itself surplus and so is not "the one to keep".
    resolution_pair_role: str = ""
    #: Ticked by default — the common answer is "yes, all of these" — except
    #: where it is held, which can never be ticked at all.
    ticked: bool = True
    segments: list = field(default_factory=list)

    @property
    def held(self) -> bool:
        return self.change_kind in FILM_HELD

    @property
    def current_rel_path(self) -> str:
        return f"{self.folder}/{self.current_name}" if self.folder \
            else self.current_name

    @property
    def target_rel_path(self) -> str:
        return f"{self.folder}/{self.target_name}" if self.folder \
            else self.target_name

    def path_on_disk(self, name: str = ""):
        """The absolute path of this file, or of a name beside it."""
        if not self.root_path:
            return None
        rel = (f"{self.folder}/{name}" if (self.folder and name)
               else (name or self.current_rel_path))
        return Path(self.root_path).joinpath(*rel.replace("\\", "/").split("/"))


@dataclass
class RenameBatch:
    """One press of Rename, as it reads afterwards."""
    batch_id: str
    renamed_at: str = ""
    file_count: int = 0
    undone: bool = False


class TidyNames:
    """Read the disagreements, rename the ones handed back."""

    def __init__(self, data_dir=None) -> None:
        # The same seam `Library`, `MatchDecisions` and `ManageDataWindow` take.
        self._data_dir = (Path(data_dir).expanduser().resolve()
                          if data_dir is not None else None)
        self._error = ""
        self._available = False

    # ------------------------------------------------------------------ paths
    def data_dir(self) -> Path:
        if self._data_dir is None:
            from .local_data.paths import data_dir

            self._data_dir = Path(data_dir(create=False)).resolve()
        return self._data_dir

    def matched_db(self) -> Path:
        return self.data_dir() / "matched_data.db"

    def local_db(self) -> Path:
        return self.data_dir() / "local_data.db"

    def error(self) -> str:
        return self._error

    def available(self) -> bool:
        return self._available

    # ------------------------------------------------------------ connections
    def _open_read(self) -> sqlite3.Connection:
        con = sqlite3.connect(f"file:{self.matched_db()}?mode=ro", uri=True,
                              timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("ATTACH DATABASE ? AS loc",
                    (f"file:{self.local_db()}?mode=ro",))
        return con

    def _open_write(self) -> sqlite3.Connection:
        """Read-write on `local_data.db`, with this feature's tables ensured.

        A library scanned before this feature has neither table, and a person
        cannot be asked to re-scan a drive before they are allowed to tidy a
        filename.  Both are `CREATE TABLE IF NOT EXISTS` and neither touches
        anything Scan or Probe writes.
        """
        con = sqlite3.connect(str(self.local_db()), timeout=10)
        con.row_factory = sqlite3.Row
        con.executescript(local_schema.LOCAL_SQL)
        con.executescript(local_schema.LOCAL_INDEX_SQL)
        local_schema.ensure_columns(con, "local_rename",
                                    local_schema.LOCAL_RENAME_COLUMNS)
        con.commit()
        return con

    # ------------------------------------------------------------- the reading
    def changes(self) -> list:
        """Every film file whose name disagrees with its title, worst first."""
        self._error = ""
        self._available = False
        try:
            con = self._open_read()
        except sqlite3.Error as exc:
            self._error = str(exc)
            return []
        try:
            rows = con.execute(
                "SELECT t.tconst, t.title_text, t.year,"
                "       l.file_id, l.root_id, l.rel_path, l.file_name,"
                "       l.file_ext, l.size_bytes, l.resolution_class,"
                "       l.width, l.height"
                "  FROM matched_title t"
                "  JOIN matched_title_file f ON f.tconst = t.tconst"
                "  JOIN loc.local_file l ON l.file_id = f.file_id"
                " WHERE t.media_kind = 'movie'"
                "   AND l.presence = 'present'"
                "   AND f.file_role = 'main'").fetchall()
            self._available = True
            roots = {str(r[0]): str(r[1] or "") for r in con.execute(
                "SELECT root_id, root_path FROM loc.local_root")}
            kept = {int(r[0]): str(r[1] or "") for r in con.execute(
                "SELECT file_id, kept_name FROM loc.local_name_keep")} \
                if self._has_table(con, "local_name_keep") else {}
        except sqlite3.Error as exc:
            self._error = str(exc)
            return []
        finally:
            con.close()

        # Every target first, so a collision is known before any row is built:
        # two files wanting one name is decided by the pair, and a row cannot
        # see its own pair.
        wanted: dict = {}
        prepared = []
        # Every copy of every title by resolution, for the same reason: a
        # second 1080p is a property of the TITLE, and a row cannot see its
        # twin.  An unprobed copy has no class and so can never be one.
        copies: dict = collections.defaultdict(list)
        for row in rows:
            target = match_filename.target_filename(
                row["title_text"], row["year"], row["file_ext"])
            folder = self._folder_of(row["rel_path"])
            key = (str(row["root_id"]), folder, target.lower())
            wanted[key] = wanted.get(key, 0) + 1
            prepared.append((row, target, folder, key))
            if row["resolution_class"]:
                copies[(str(row["tconst"]), str(row["resolution_class"]))
                       ].append(row)

        out = []
        for row, target, folder, key in prepared:
            current = str(row["file_name"] or "")
            tconst = str(row["tconst"])
            resolution = str(row["resolution_class"] or "")

            def stand_ins(at):
                # A cropped copy is never a spare of an uncropped one, by
                # name or by shape (Ian, 2026-12-26): they are two pictures.
                return [t for t in copies.get((tconst, at), [])
                        if int(t["file_id"]) != int(row["file_id"])
                        and match_versions.same_picture(row, t)]

            twins = stand_ins(resolution)
            # A 1080p beside a 720p of the same film (§23.4b).  The 720p is
            # always the surplus.  The 1080p is the keeper only when it is the
            # sole 1080p — beside another 1080p it is a same-resolution
            # duplicate first, and stays in the destructive hue.
            higher, lower = RESOLUTION_PAIR
            pair_role = ""
            if resolution == lower and stand_ins(higher):
                pair_role = LOWER_COPY
            elif resolution == higher and not twins and stand_ins(lower):
                pair_role = HIGHER_COPY
            if pair_role and not twins:
                twins = stand_ins(lower if pair_role == HIGHER_COPY
                                  else higher)
            twin = ""
            if twins:
                # Listed whether or not the name is wrong, and whether or
                # not it was kept: the finding is about the disk, not the
                # name, and a kept name does not settle it.  A copy that
                # ALSO wants a rename is held here rather than offered
                # there — the rename shows up for whichever copy survives.
                kind = DUPLICATE
                twin = self._twin_of(twins)
                target = target or current
            else:
                if not target or target == current:
                    continue
                # A name they already looked at and kept — but only while it
                # is still that name.  Renaming it by hand lapses the refusal.
                if kept.get(int(row["file_id"])) == current:
                    continue
                kind = (HELD if wanted[key] > 1
                        else match_filename.classify_change(current, target))
            out.append(NameChange(
                file_id=int(row["file_id"]), root_id=str(row["root_id"] or ""),
                root_path=roots.get(str(row["root_id"]), ""), folder=folder,
                current_name=current, target_name=target, change_kind=kind,
                title_text=str(row["title_text"] or ""), year=row["year"],
                tconst=str(row["tconst"] or ""), size_bytes=row["size_bytes"],
                resolution_class=row["resolution_class"], twin_rel_path=twin,
                resolution_pair_role=pair_role if kind == DUPLICATE else "",
                ticked=kind not in FILM_HELD,
                segments=match_filename.diff_segments(current, target)))

        order = match_filename.CHANGE_ORDER
        # Duplicates sort by title first so a pair sits together even when
        # the two names do not share a prefix, then best resolution first so a
        # 1080p sits directly above the 720p it makes surplus (§23.4b).
        dup = DUPLICATE
        out.sort(key=lambda c: (order.index(c.change_kind)
                                if c.change_kind in order else len(order),
                                c.title_text.lower()
                                if c.change_kind == dup else "",
                                RESOLUTION_RANK.get(c.resolution_class or "",
                                                    len(RESOLUTION_RANK))
                                if c.change_kind == dup else 0,
                                c.current_name.lower()))
        return out

    @staticmethod
    def _twin_of(twins) -> str:
        """The other copy by rel path.  Three or more are counted rather than
        listed; the row is a flag, not a report, and each copy has its own
        row with its own size."""
        first = str(twins[0]["rel_path"] or "").replace("\\", "/")
        if len(twins) == 1:
            return first
        return "%s and %d more" % (first, len(twins) - 1)

    @staticmethod
    def _folder_of(rel_path: str) -> str:
        path = str(rel_path or "").replace("\\", "/")
        return path.rsplit("/", 1)[0] if "/" in path else ""

    @staticmethod
    def _has_table(con: sqlite3.Connection, name: str) -> bool:
        try:
            return bool(con.execute(
                "SELECT 1 FROM loc.sqlite_master WHERE type='table' AND name=?",
                (name,)).fetchone())
        except sqlite3.Error:
            return False

    # ------------------------------------------------------------- the writing
    def rename(self, changes, report=None) -> dict:
        """Rename what is handed in.  Returns counts and the batch id.

        The order per file is **rename, then record, then update** — and the
        record is written first for the one that matters: a crash between the
        rename and the database leaves a row saying what happened, which is
        recoverable, while the reverse leaves a library pointing at a file that
        no longer answers to that name.

        A file that is already gone, already renamed, or whose target is
        occupied is **skipped and counted**, never guessed at.  A run that
        cannot do everything must still do the rest: the alternative is 600
        renames abandoned over one file somebody moved.
        """
        wanted = [c for c in changes if c.ticked and not c.held]
        result = {"batch_id": "", "renamed": 0, "skipped": 0, "reasons": []}
        if not wanted:
            return result
        batch = uuid.uuid4().hex[:12]
        now = local_store.utc_now()
        result["batch_id"] = batch

        con = self._open_write()
        try:
            for change in wanted:
                source = change.path_on_disk()
                target = change.path_on_disk(change.target_name)
                why = (self._refuse(source, target)
                       or self._refuse_in_library(
                           con, change.root_id, change.target_rel_path,
                           change.file_id))
                if why:
                    result["skipped"] += 1
                    result["reasons"].append((change.current_name, why))
                    if report:
                        report("%s — %s" % (change.current_name, why))
                    continue
                try:
                    os.replace(source, target)
                except OSError as exc:
                    result["skipped"] += 1
                    result["reasons"].append((change.current_name, str(exc)))
                    if report:
                        report("%s — %s" % (change.current_name, exc))
                    continue
                try:
                    self._drop_ghost(con, change.root_id,
                                     change.target_rel_path, change.file_id)
                    con.execute(
                        "INSERT INTO local_rename (batch_id, file_id, root_id,"
                        " old_rel_path, new_rel_path, renamed_at)"
                        " VALUES (?,?,?,?,?,?)",
                        (batch, change.file_id, change.root_id,
                         change.current_rel_path, change.target_rel_path, now))
                    self._point_at(con, change.file_id, change.target_rel_path,
                                   change.target_name)
                    con.commit()
                except sqlite3.Error as exc:
                    # The net under ``_refuse_in_library``: the disk has
                    # moved and the library refused to follow, so the disk
                    # is put back and this one file is skipped WITH a reason.
                    # Never a renamed file the library does not know about.
                    con.rollback()
                    self._put_back(target, source)
                    result["skipped"] += 1
                    result["reasons"].append((change.current_name, str(exc)))
                    if report:
                        report("%s — %s" % (change.current_name, exc))
                    continue
                result["renamed"] += 1
        finally:
            con.close()
        return result

    @staticmethod
    def _refuse(source, target) -> str:
        """Why this one file must not be renamed, or empty."""
        if source is None or target is None:
            return "its root folder is not configured"
        if not source.exists():
            return "it is not where the library says it is"
        if target.exists() and str(target).lower() != str(source).lower():
            return "something else is already called that"
        return ""

    @staticmethod
    def _refuse_in_library(con: sqlite3.Connection, root_id: str,
                           rel_path: str, file_id: int) -> str:
        """Why the LIBRARY must not take this rename, or empty — the disk's
        twin, ``_refuse``, and the half that was missing until 2026-09-05.

        ``local_file`` is ``UNIQUE (root_id, rel_path)`` and Scan never
        deletes a row: a file that vanished keeps its row as ``missing`` at
        the path it had.  So the disk can be clear at the target and the
        table still occupied — and ``os.replace`` then succeeded, the
        ``UPDATE`` behind it raised ``IntegrityError``, the rename's log row
        rolled back with it, and the batch stopped.  A file renamed on disk
        with the library still pointing at the old name, and no record of
        either.  In TV mode the exception also escaped the worker thread and
        left the window's Rename dead until the app was restarted.

        A **present** row at the target that is not this file is refused
        outright: the disk check should have caught it, and when it did not
        the two disagree about the drive, which Scan settles and this must
        not.  A **missing** row is a ghost, and ``_drop_ghost`` takes it —
        this is not a refusal, it is the case the fix exists for.
        """
        row = con.execute(
            "SELECT file_id, presence FROM local_file"
            " WHERE root_id = ? AND rel_path = ? AND file_id != ?",
            (root_id, rel_path, file_id)).fetchone()
        if row is None:
            return ""
        if (row["presence"] or "") != "missing":
            return ("the library holds another file by that name — "
                    "run Scan first")
        return ""

    @staticmethod
    def _drop_ghost(con: sqlite3.Connection, root_id: str, rel_path: str,
                    file_id: int) -> int:
        """Delete the ``missing`` row, if any, that holds the path ``file_id``
        is about to take — and the probe rows under it.  Returns 1 or 0.

        The one place this project deletes a ``local_file`` row, and why it
        is allowed here: ``_refuse`` has just confirmed nothing is on disk at
        that path, and ``_refuse_in_library`` that the row is ``missing``.
        The row describes a file that is verifiably gone, at a path a
        different, present file is taking over.  Keeping it is not neutral:
        the next Scan finds the renamed file at the ghost's path and REVIVES
        the ghost's ``file_id`` as "content changed" (``scan.py``'s branch),
        leaving the real row ``missing`` — the two files swap identities
        behind every probe row, match and log entry that names them.  The
        rename log is left alone: it is history, and it may name the ghost.
        """
        row = con.execute(
            "SELECT file_id FROM local_file WHERE root_id = ? AND rel_path = ?"
            " AND file_id != ? AND presence = 'missing'",
            (root_id, rel_path, file_id)).fetchone()
        if row is None:
            return 0
        ghost = int(row["file_id"])
        con.execute("DELETE FROM local_stream WHERE file_id = ?", (ghost,))
        con.execute("DELETE FROM local_probe_raw WHERE file_id = ?", (ghost,))
        con.execute("DELETE FROM local_name_keep WHERE file_id = ?", (ghost,))
        con.execute("DELETE FROM local_file WHERE file_id = ?", (ghost,))
        return 1

    @staticmethod
    def _put_back(moved_to, came_from) -> None:
        """Reverse one disk move after its library write failed.  Best
        effort and silent: the caller is already reporting the write's own
        error, and a second failure here leaves the disk in the state the
        error already describes."""
        try:
            if Path(moved_to).exists() and not Path(came_from).exists():
                os.replace(moved_to, came_from)
        except OSError:
            pass

    @staticmethod
    def _point_at(con: sqlite3.Connection, file_id: int, rel_path: str,
                  file_name: str) -> None:
        """Move the library's own pointer, in the same breath as the disk."""
        con.execute(
            "UPDATE local_file SET rel_path = ?, file_name = ? "
            " WHERE file_id = ?", (rel_path, file_name, file_id))

    # ---------------------------------------------------------------- the undo
    def batches(self, limit: int = 12) -> list:
        """The most recent presses of Rename, newest first."""
        try:
            con = self._open_write()
        except sqlite3.Error:
            return []
        try:
            rows = con.execute(
                "SELECT batch_id, MAX(renamed_at) AS at, COUNT(*) AS n,"
                "       SUM(undone_at IS NOT NULL) AS undone"
                "  FROM local_rename GROUP BY batch_id"
                " ORDER BY at DESC LIMIT ?", (limit,)).fetchall()
            return [RenameBatch(batch_id=str(r["batch_id"]),
                                renamed_at=str(r["at"] or ""),
                                file_count=int(r["n"] or 0),
                                undone=bool(r["undone"] and r["undone"] == r["n"]))
                    for r in rows]
        except sqlite3.Error:
            return []
        finally:
            con.close()

    def last_batch(self):
        """The newest batch that has not been undone, or ``None``."""
        return next((b for b in self.batches() if not b.undone), None)

    def undo_batch(self, batch_id: str, report=None) -> dict:
        """Put one batch back, newest rename first.

        Newest first within the batch because two renames in one batch can
        chain — A takes B's old name only after B has moved — and undoing them
        in the order they happened would put A back onto a name B still holds.
        """
        result = {"restored": 0, "skipped": 0, "reasons": []}
        con = self._open_write()
        try:
            rows = con.execute(
                "SELECT rename_id, file_id, root_id, old_rel_path, new_rel_path"
                "  FROM local_rename WHERE batch_id = ? AND undone_at IS NULL"
                " ORDER BY rename_id DESC", (batch_id,)).fetchall()
            roots = {str(r[0]): str(r[1] or "") for r in con.execute(
                "SELECT root_id, root_path FROM local_root")}
            now = local_store.utc_now()
            for row in rows:
                root = roots.get(str(row["root_id"]), "")
                if not root:
                    result["skipped"] += 1
                    continue
                base = Path(root)
                source = base.joinpath(*str(row["new_rel_path"]).split("/"))
                target = base.joinpath(*str(row["old_rel_path"]).split("/"))
                why = self._refuse(source, target)
                if why:
                    result["skipped"] += 1
                    result["reasons"].append((row["new_rel_path"], why))
                    if report:
                        report("%s — %s" % (row["new_rel_path"], why))
                    continue
                try:
                    os.replace(source, target)
                except OSError as exc:
                    result["skipped"] += 1
                    result["reasons"].append((row["new_rel_path"], str(exc)))
                    continue
                con.execute("UPDATE local_rename SET undone_at = ?"
                            " WHERE rename_id = ?", (now, row["rename_id"]))
                self._point_at(con, int(row["file_id"]),
                               str(row["old_rel_path"]),
                               str(row["old_rel_path"]).rsplit("/", 1)[-1])
                con.commit()
                result["restored"] += 1
        finally:
            con.close()
        return result

    # --------------------------------------------------------------- refusals
    def keep(self, change) -> None:
        """Record that this name is to be left alone."""
        con = self._open_write()
        try:
            con.execute(
                "INSERT OR REPLACE INTO local_name_keep"
                " (file_id, kept_name, created_at) VALUES (?,?,?)",
                (change.file_id, change.current_name, local_store.utc_now()))
            con.commit()
        finally:
            con.close()

    def unkeep(self, change) -> None:
        con = self._open_write()
        try:
            con.execute("DELETE FROM local_name_keep WHERE file_id = ?",
                        (change.file_id,))
            con.commit()
        finally:
            con.close()

    def kept_count(self) -> int:
        try:
            con = sqlite3.connect(f"file:{self.local_db()}?mode=ro", uri=True,
                                  timeout=10)
        except sqlite3.Error:
            return 0
        try:
            return int(con.execute(
                "SELECT COUNT(*) FROM local_name_keep").fetchone()[0])
        except sqlite3.Error:
            return 0
        finally:
            con.close()


# ================================================================ television
#
# §23b.  The same comparison as above, one field longer, and with three things
# a film never needed: a file can MOVE (into a season folder, into `Season 00`,
# out to the film archive, out of a folder it shares with another show), a
# FOLDER can be renamed, and a row can stand for a whole series.  Everything
# is still a comparison against what the library already agreed -- no scoring
# -- with one deliberate exception: a name that claims TWO episodes, or a name
# whose title is another episode's, is weighed against the catalogue's own
# episode list and runtimes (§23b.2), because "which episode is this file"
# is a question the library cannot answer from the code alone.

#: The one folder every extra goes to, per series.
EXTRAS_SEASON = 0

#: Where a film that was filed inside a series folder goes: the film archive's
#: root, flat, like every other film.  Ian's call, 2026-09-04, over a Films
#: folder per archive.  It crosses drives, so the move is a copy and a delete
#: rather than a rename, and it is the one operation here that takes time.
FILM_ROOT_NAME = "Film Archive"

#: How far a file's length may sit from the catalogue's runtime and still be
#: "that runtime".  A quarter: broadcast runtimes are rounded and a remux
#: keeps its credits.
RUNTIME_SLACK = 0.25
#: An episode the catalogue itself runs this much longer than its season's
#: usual is a double-length episode counted as ONE -- *Exit 9B* at 23 minutes
#: in a season of elevens.  A file of that length is that one episode, not
#: two.
LONG_EPISODE = 1.5
#: A file this much longer than its season's usual file holds two episodes,
#: whatever the catalogue's rounded runtimes say.
DOUBLE_FILE = 1.6

_SEASON_IN_NAME_RE = re.compile(r"^\s*(?:season|series|s)\s*\d{1,2}\b", re.I)


@dataclass
class TvChange:
    """One rename, move, folder rename, folder creation or removal on the TV
    side."""
    scope: str                       # file | folder | create
    change_kind: str
    tconst: str = ""
    title_text: str = ""
    year: int | None = None
    root_id: str = ""
    root_path: str = ""
    new_root_id: str = ""            # "" = same root; a film leaving for r1
    new_root_path: str = ""
    file_id: int | None = None
    old_rel: str = ""                # file: rel path.  folder: rel folder.
    new_rel: str = ""                # create: the folder to make
    current_name: str = ""           # what the row shows over what
    target_name: str = ""
    reason: str = ""                 # "season 4 — the only season aired in 2020"
    file_count: int = 0              # folder and create rows
    size_bytes: int | None = None
    resolution_class: str | None = None
    ticked: bool = False
    segments: list = field(default_factory=list)
    #: `already in the film archive`: the file goes, the copy stays.
    removes: bool = False

    @property
    def held(self) -> bool:
        return self.change_kind in match_filename.TV_HELD

    @property
    def moves(self) -> bool:
        return self.scope == "file" and (
            self.new_root_id or self._folder(self.old_rel) != self._folder(self.new_rel))

    @staticmethod
    def _folder(rel: str) -> str:
        return rel.rsplit("/", 1)[0] if "/" in rel else ""

    def source_path(self):
        return _join(self.root_path, self.old_rel)

    def target_path(self):
        return _join(self.new_root_path or self.root_path, self.new_rel)

    # the film rows' API, so one row widget can draw either
    @property
    def current_rel_path(self) -> str:
        return self.old_rel

    def path_on_disk(self, name: str = ""):
        return self.source_path()


def _join(root: str, rel: str):
    if not root:
        return None
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p]
    return Path(root).joinpath(*parts) if parts else Path(root)


def _common_folder(folders) -> str:
    """The deepest folder every one of `folders` is inside, or ``""``."""
    parts = None
    for f in folders:
        segs = [s for s in str(f).split("/") if s]
        if parts is None:
            parts = segs
        else:
            n = 0
            while n < len(parts) and n < len(segs) and parts[n] == segs[n]:
                n += 1
            parts = parts[:n]
        if not parts:
            return ""
    return "/".join(parts or [])


def _median(values) -> float | None:
    vals = sorted(v for v in values if v)
    if not vals:
        return None
    mid = len(vals) // 2
    return float(vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2)


class TidyTv:
    """The television half of Window 9.  Reads with `TidyNames`' connections,
    and -- for the two questions the library cannot answer alone -- the
    catalogue's episode table, read-only, if it is there."""

    def __init__(self, tidy: TidyNames) -> None:
        self.tidy = tidy
        self._left_alone = 0
        self._film_root = ("", "")
        self._online = None
        self._episodes_cache: dict = {}
        self._pin_moves: dict = {}

    def left_alone(self) -> int:
        return self._left_alone

    # ---------------------------------------------------------- the catalogue
    def _open_online(self):
        path = self.tidy.data_dir() / "online_data.db"
        if not path.exists():
            return None
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
            con.execute("SELECT 1 FROM title_episode LIMIT 1")
            return con
        except sqlite3.Error:
            return None

    def _episodes(self, tconst: str) -> dict:
        """``{(season, episode): (title, runtime_minutes)}`` for one series,
        from the catalogue; empty when it cannot be read.  **Absence is never
        evidence** -- a caller that gets nothing must hold, not guess."""
        if tconst in self._episodes_cache:
            return self._episodes_cache[tconst]
        out: dict = {}
        if self._online is not None:
            try:
                for s, e, name, runtime in self._online.execute(
                        "SELECT e.season_number, e.episode_number,"
                        "       t.primary_title, t.runtime_minutes"
                        "  FROM title_episode e"
                        "  LEFT JOIN title t ON t.tconst = e.tconst"
                        " WHERE e.parent_tconst = ?", (tconst,)):
                    if s is None or e is None:
                        continue
                    out[(int(s), int(e))] = (str(name or ""), runtime)
            except sqlite3.Error:
                out = {}
        self._episodes_cache[tconst] = out
        return out

    # ------------------------------------------------------------- the reading
    def changes(self) -> list:
        """Every TV file, season folder and series folder the library would
        name differently -- and every film filed inside a series folder --
        worst first."""
        tidy = self.tidy
        tidy._error = ""
        tidy._available = False
        self._left_alone = 0
        self._episodes_cache = {}
        self._pin_moves = {}
        try:
            con = tidy._open_read()
        except sqlite3.Error as exc:
            tidy._error = str(exc)
            return []
        try:
            files = con.execute(
                "SELECT t.tconst, t.title_text, t.year, t.media_kind,"
                "       f.file_role, f.season_number, f.episode_number,"
                "       f.episode_title, f.part_number,"
                "       l.file_id, l.root_id, l.rel_path, l.file_name,"
                "       l.file_ext, l.size_bytes, l.resolution_class,"
                "       l.duration_s, l.width, l.height"
                "  FROM matched_title t"
                "  JOIN matched_title_file f ON f.tconst = t.tconst"
                "  JOIN loc.local_file l ON l.file_id = f.file_id"
                " WHERE l.presence = 'present'").fetchall()
            tidy._available = True
            roots = {str(r[0]): (str(r[1] or ""), str(r[2] or "")) for r in
                     con.execute("SELECT root_id, root_path, root_label"
                                 "  FROM loc.local_root")}
            all_names = collections.defaultdict(set)
            sizes: dict = {}
            for r in con.execute("SELECT root_id, rel_path, size_bytes"
                                 " FROM loc.local_file WHERE presence = 'present'"):
                key = str(r[1]).replace("\\", "/").lower()
                all_names[str(r[0])].add(key)
                sizes[(str(r[0]), key)] = r[2]
            kept = {int(r[0]): str(r[1] or "") for r in con.execute(
                "SELECT file_id, kept_name FROM loc.local_name_keep")} \
                if tidy._has_table(con, "local_name_keep") else {}
            pinned_folders = {str(r[0]) for r in con.execute(
                "SELECT pin_key FROM matched_pin WHERE pin_scope = 'folder'")}
            # The rename log, oldest first: what a file was called before
            # this program touched it, for the never-lose rule (§23b.2).
            past_names: dict = collections.defaultdict(list)
            if tidy._has_table(con, "local_rename"):
                for r in con.execute(
                        "SELECT file_id, old_rel_path FROM loc.local_rename"
                        " WHERE undone_at IS NULL ORDER BY rename_id"):
                    past_names[int(r[0])].append(str(r[1]).replace("\\", "/"))
        except sqlite3.Error as exc:
            tidy._error = str(exc)
            return []
        finally:
            con.close()

        film_root = next(((rid, path) for rid, (path, name) in roots.items()
                          if name == FILM_ROOT_NAME), ("", ""))
        self._film_root = film_root
        self._online = self._open_online()

        out: list = []
        by_series: dict = collections.defaultdict(list)
        try:
            for row in files:
                rel = str(row["rel_path"]).replace("\\", "/")
                if row["media_kind"] == "movie":
                    if "/" in rel and str(row["root_id"]) != film_root[0]:
                        out.extend(self._film_rows(row, rel, roots, film_root,
                                                   all_names, sizes, kept))
                    continue
                by_series[str(row["tconst"])].append((row, rel))

            # Where every series lives, before any is read: whether a series
            # can be renamed in place depends on who else lives in its top
            # folder, and knowing that needs every series' home first.
            homes = self._homes(by_series)
            for tconst, members in by_series.items():
                out.extend(self._series_rows(
                    tconst, members, roots, pinned_folders, kept, all_names,
                    homes, past_names))
        finally:
            if self._online is not None:
                self._online.close()
                self._online = None

        order = match_filename.TV_CHANGE_ORDER
        out.sort(key=lambda c: (order.index(c.change_kind)
                                if c.change_kind in order else len(order),
                                c.title_text.lower(), c.old_rel.lower()))
        return out

    @staticmethod
    def _homes(by_series: dict) -> dict:
        """``{tconst: top folder}`` for every series that is renamed IN
        PLACE, ``""`` for every series that moves OUT into its own.

        A series stays where it is when its files all sit under one top
        folder that it OWNS: its files spread over that folder's direct
        children (`Lucifer · 2016/Season 01`, `/Season 00`), or it is the only
        series under that folder at all (Ewoks, in its one season folder).
        Two owners (`Pokemon`, home to Pokémon and to Concierge's Season
        00), or none (`Sailor Moon`, where the 1992 series lives in `1-)
        Original` and Crystal in `2-) Crystal`), and everyone moves out.  A
        guest -- Rohan in `JoJo's Bizarre Adventure/Thus Spoke Kishibe
        Rohan` -- moves out and the owner is renamed once it has gone.
        """
        tops: dict = {}
        commons: dict = {}
        for tconst, members in by_series.items():
            folders = [rel.rsplit("/", 1)[0] for _r, rel in members if "/" in rel]
            if not folders:
                tops[tconst] = None
                continue
            tops[tconst] = {f.split("/")[0] for f in folders}
            commons[tconst] = _common_folder(folders)
        owners: dict = collections.defaultdict(set)
        tenants: dict = collections.defaultdict(set)
        for tconst, top in tops.items():
            if top is None or len(top) != 1:
                continue
            folder = next(iter(top))
            tenants[folder].add(tconst)
            if commons[tconst] == folder:
                owners[folder].add(tconst)
        homes: dict = {}
        for tconst, top in tops.items():
            if top is None:
                homes[tconst] = None
                continue
            if len(top) != 1:
                homes[tconst] = ""
                continue
            folder = next(iter(top))
            own = owners.get(folder, set())
            if len(own) == 1 and tconst in own:
                homes[tconst] = folder
            elif not own and len(tenants[folder]) == 1:
                homes[tconst] = folder
            else:
                homes[tconst] = ""
        return homes

    # ---- films filed inside a series folder ------------------------------
    def _film_rows(self, row, rel, roots, film_root, all_names, sizes, kept):
        root_id = str(row["root_id"])
        root_path = roots.get(root_id, ("", ""))[0]
        current = str(row["file_name"] or "")
        if kept.get(int(row["file_id"])) == current:
            return []
        target = match_filename.target_filename(
            row["title_text"], row["year"], row["file_ext"])
        if not target or not film_root[0]:
            self._left_alone += 1
            return []
        kind = "films leave the series folder"
        reason = "a film, filed under %s" % rel.split("/")[0]
        removes = False
        # Two copies cannot become one name in the film archive -- a copy
        # already there, or two films here wanting one name.  A copy already
        # there of exactly the same size is the same file: a move that
        # copied and then could not delete its source, or a hand copy.  That
        # one is offered as a removal of the source, never a rename.
        if target.lower() in all_names.get(film_root[0], set()):
            there = sizes.get((film_root[0], target.lower()))
            if there and row["size_bytes"] and int(there) == int(row["size_bytes"]):
                kind = "already in the film archive"
                reason = "an identical copy is already there (%.2f GB)" % (
                    int(there) / 1e9)
                removes = True
            else:
                kind = HELD
        change = TvChange(
            scope="file", change_kind=kind, tconst=str(row["tconst"]),
            title_text=str(row["title_text"] or ""), year=row["year"],
            root_id=root_id, root_path=root_path,
            new_root_id=film_root[0], new_root_path=film_root[1],
            file_id=int(row["file_id"]), old_rel=rel, new_rel=target,
            current_name=current, target_name=target,
            reason=reason,
            size_bytes=row["size_bytes"],
            resolution_class=row["resolution_class"],
            ticked=False, removes=removes,
            segments=match_filename.diff_segments(current, target))
        return [change]

    # ---- one series --------------------------------------------------------
    def _series_rows(self, tconst, members, roots, pinned_folders, kept,
                     all_names, homes, past_names):
        out: list = []
        row0 = members[0][0]
        title, year = str(row0["title_text"] or ""), row0["year"]
        root_id = str(row0["root_id"])
        root_path = roots.get(root_id, ("", ""))[0]
        head = match_filename.series_folder_name(title, year)
        if not head:
            return []
        names_here = all_names.get(root_id, set())

        # Files at a root's top level (the ten television rows in the film
        # archive) have no series folder and are left alone -- dragging a
        # flat miniseries into a folder would be this feature's worst
        # regression (§23b.7).
        flat = [m for m in members if "/" not in m[1]]
        self._left_alone += len(flat)
        housed = [m for m in members if "/" in m[1]]
        if not housed:
            return []
        home = homes.get(tconst) or ""

        # **In place, or out.**  A series is renamed IN PLACE when its home is
        # a top-level folder that no other series calls home; otherwise --
        # its files spread over two top folders (the Sword Art Online
        # sub-series), its home nested inside somebody else's folder
        # (`Sailor Moon/2-) Crystal`), or its top folder also the home of
        # another series (`Pokemon`) -- it is moved OUT into a folder of its
        # own at the root, season by season.  A folder another title still
        # calls home is never renamed: the renamer's job there is to not make
        # it worse, and the other title's own extraction will empty it.
        in_place = bool(home)
        series_folder = home if in_place else head
        catalogue = self._episodes(tconst)

        # ---- what each file IS, before any name is built: the code the
        # evidence settles on, the title it deserves, and its part.
        resolved: dict = {}          # file_id -> dict
        by_season_durations: dict = collections.defaultdict(list)
        for row, rel in housed:
            if row["file_role"] == "episode" and row["duration_s"]:
                by_season_durations[row["season_number"]].append(
                    float(row["duration_s"]) / 60.0)          # minutes, like the catalogue
        season_medians = {s: _median(v) for s, v in by_season_durations.items()}

        for row, rel in housed:
            folder, name = rel.rsplit("/", 1)
            stem, ext = os.path.splitext(name)
            if row["file_role"] == "extra":
                continue
            if row["episode_number"] is None:
                continue
            resolved[int(row["file_id"])] = self._resolve_episode(
                row, stem, title, catalogue, season_medians, past_names)

        # ---- claims: one code, one file.  Resolution copies are told apart
        # by where the household kept them (§23b.4); halves of an episode
        # beside a whole one are copies too, and are held.  Where the
        # catalogue numbers the series straight through -- One Piece, 1,175
        # episodes in one season on IMDb, twenty seasons in the household --
        # the episode number alone names the episode, so `S01E63` in an
        # uncropped folder and `S02E63` in `Season 02` are one episode, and
        # the copy takes the primary's season.
        straight = self._numbers_straight(catalogue) and \
            self._household_straight(housed, resolved)
        claims: dict = collections.defaultdict(list)
        for row, rel in housed:
            res = resolved.get(int(row["file_id"]))
            if res is None:
                continue
            claims[(None if straight else res["season"], res["episode"],
                    res["episode_end"], res["segment"])].append((row, rel, res))
        # A folder is a season's own when it is a direct child of the
        # series folder and every episode in it is that season's.
        claimants: dict = collections.defaultdict(set)
        for row, rel, res in [(r, rel, resolved[int(r["file_id"])])
                              for r, rel in housed
                              if int(r["file_id"]) in resolved]:
            folder = rel.rsplit("/", 1)[0]
            if in_place and folder.startswith(series_folder + "/") \
                    and folder.count("/") == series_folder.count("/") + 1:
                claimants[folder].add(res["season"])
        season_folder_of: dict = {}
        for folder, seasons in claimants.items():
            if len(seasons) == 1:
                season = next(iter(seasons))
                if season in (None, EXTRAS_SEASON):
                    continue
                other = season_folder_of.get(season)
                if other is None or self._prefer_folder(folder, other, title, year, season):
                    season_folder_of[season] = folder
        for key, group in claims.items():
            if len(group) < 2:
                continue
            whole = [g for g in group if g[2]["part"] is None]
            parts = [g for g in group if g[2]["part"] is not None]
            if whole and parts:
                for g in group:
                    g[2]["held"] = "two files, one episode"
                continue
            if parts:
                # halves of one episode with the same part number
                seen = collections.Counter(g[2]["part"] for g in parts)
                if any(n > 1 for n in seen.values()):
                    for g in group:
                        g[2]["held"] = "two files, one episode"
                continue
            self._tell_copies_apart(group, series_folder, season_folder_of, title)
            if straight:
                # every copy wears the primary's season, so the codes agree
                primary = next((g for g in group if not g[2].get("variant")
                                and not g[2].get("held")), None)
                if primary is not None:
                    for g in group:
                        if g[2].get("variant"):
                            g[2]["season"] = primary[2]["season"]

        # ---- the rows, file by file
        creates: dict = {}
        extra_season: dict = {}
        for row, rel in housed:
            if row["file_role"] != "extra":
                continue
            season = row["season_number"]
            if season in (None, EXTRAS_SEASON):
                # An extra already in Season 00 said its season by the
                # folder it came from; the rename log still knows.
                for old in past_names.get(int(row["file_id"]), []):
                    for name in old.split("/")[:-1]:
                        m = match_filename._SEASON_WORD_RE.search(name)
                        if m and int(re.sub(r"\D", "", m.group(0))) > 0:
                            season = int(re.sub(r"\D", "", m.group(0)))
                    if season not in (None, EXTRAS_SEASON):
                        break
            extra_season[int(row["file_id"])] = season
        extras_seasons = {s for s in extra_season.values() if s not in (None, EXTRAS_SEASON)}
        for row, rel in housed:
            root = roots.get(str(row["root_id"]), ("", ""))[0]
            folder, name = rel.rsplit("/", 1)
            stem, ext = os.path.splitext(name)
            if kept.get(int(row["file_id"])) == name:
                continue
            if row["file_role"] == "extra":
                out.extend(self._extra_rows(
                    row, rel, series_folder, head, title, year, root,
                    in_place, len(extras_seasons) > 1, creates,
                    extra_season.get(int(row["file_id"]))))
                continue
            res = resolved.get(int(row["file_id"]))
            if res is None:
                self._left_alone += 1
                continue
            target = match_filename.episode_filename(
                title, year, res["season"], res["episode"], res["title"], ext,
                episode_end=res["episode_end"], segment=res["segment"],
                part=res["part"], variant=res.get("variant", ""))
            if not target:
                continue
            # Which folder it belongs in.
            season = res["season"]
            if season in (None, EXTRAS_SEASON):
                target_folder = "%s/%s" % (series_folder, match_filename.season_folder_name(
                    title, year, EXTRAS_SEASON))
            elif in_place and season in season_folder_of:
                target_folder = season_folder_of[season]
            else:
                arc = self._arc_for(rel, title, in_place, series_folder)
                target_folder = "%s/%s" % (series_folder, match_filename.season_folder_name(
                    title, year, season, arc))
            new_rel = "%s/%s" % (target_folder, target)
            if new_rel == rel:
                continue
            kind = match_filename.classify_tv_change(stem, os.path.splitext(target)[0],
                                                     season, res["episode"])
            reason = res.get("reason", "")
            if res.get("held"):
                kind = res["held"]
            elif res.get("hold_double"):
                kind = "two episodes in one file"
            elif res.get("variant"):
                kind = "a copy gets a variant tag"
                reason = "a second copy of %s" % match_filename.episode_code(
                    season, res["episode"], res["episode_end"], res["segment"])
            elif kind == "the season would change":
                reason = self._season_reason(season, match_filename.split_episode_name(stem)["season"], rel)
            elif kind == "the episode code would change":
                pass
            elif not in_place:
                kind = "a series gets its own folder"
                reason = "out of %s" % rel.split("/")[0]
            elif folder != target_folder:
                if target_folder in claimants or self._folder_exists(all_names, root_id, target_folder):
                    kind = ("a season folder would be merged"
                            if folder.count("/") == series_folder.count("/") + 1
                            and folder in claimants else "episodes into a season folder")
                else:
                    kind = "episodes into a season folder"
                reason = reason or "from %s" % folder.split("/")[-1]
            if folder != target_folder and not self._folder_exists(all_names, root_id, target_folder) \
                    and not res.get("held") and not res.get("hold_double"):
                creates.setdefault(target_folder, 0)
                creates[target_folder] += 1
            change = TvChange(
                scope="file", change_kind=kind, tconst=tconst,
                title_text=title, year=year, root_id=root_id, root_path=root,
                file_id=int(row["file_id"]), old_rel=rel, new_rel=new_rel,
                current_name=name, target_name=target, reason=reason,
                size_bytes=row["size_bytes"],
                resolution_class=row["resolution_class"],
                ticked=kind in match_filename.TV_TICKED_BY_DEFAULT,
                segments=match_filename.diff_segments(name, target))
            out.append(change)

        # ---- one create row per folder, counting its files -- the series
        # folder itself when the series moves out and it is not there yet.
        if not in_place and not self._folder_exists(all_names, root_id, head) \
                and any(k.startswith(head + "/") for k in creates):
            creates.setdefault(head, 0)
        for new_folder, n in sorted(creates.items()):
            out.append(TvChange(
                scope="create",
                change_kind=("a series gets its own folder" if not in_place
                             else ("extras to Season 00"
                                   if new_folder.endswith(" - Season %02d" % EXTRAS_SEASON)
                                   else "episodes into a season folder")),
                tconst=tconst, title_text=title, year=year,
                root_id=root_id, root_path=root_path, new_rel=new_folder,
                current_name="", target_name=new_folder.split("/")[-1],
                file_count=n))

        if not in_place:
            return out

        # ---- season folder rows: the direct children a season lives in.
        for season, folder in season_folder_of.items():
            current = folder.split("/")[-1]
            # An arc may live in the series folder's name rather than the
            # season's -- `Haikyuu!! To The Top · 2020/Season 01` -- and the
            # series folder is about to lose it.  The season folder keeps it.
            arc = match_filename.arc_of_folder(current, title) or (
                self._plain_arc(match_filename.arc_of_folder(series_folder, title))
                if series_folder != head else "")
            target = match_filename.season_folder_name(title, year, season, arc)
            if not target or target == current:
                continue
            new_rel = "%s/%s" % (series_folder, target)
            kind = "a season folder would be renamed"
            if new_rel.lower() != folder.lower() and self._folder_exists(
                    all_names, root_id, new_rel):
                kind = HELD
            n = sum(1 for _r, rel in members if rel.startswith(folder + "/"))
            out.append(TvChange(
                scope="folder", change_kind=kind, tconst=tconst,
                title_text=title, year=year, root_id=root_id, root_path=root_path,
                old_rel=folder, new_rel=new_rel, current_name=current,
                target_name=target, file_count=n,
                ticked=(kind != HELD and match_filename.classify_change(
                    current, target) == "punctuation only"),
                segments=match_filename.diff_segments(current, target)))

        # ---- the series folder row: one per series, unticked.
        if series_folder != head:
            kind = "the series would be renamed"
            if series_folder.lower() != head.lower() and self._folder_exists(
                    all_names, root_id, head):
                kind = HELD
            out.append(TvChange(
                scope="folder", change_kind=kind, tconst=tconst,
                title_text=title, year=year, root_id=root_id, root_path=root_path,
                old_rel=series_folder, new_rel=head, current_name=series_folder,
                target_name=head, file_count=len(housed),
                ticked=False,
                segments=match_filename.diff_segments(series_folder, head)))
        return out

    # ---- what one episode file is ------------------------------------------
    def _resolve_episode(self, row, stem, title, catalogue, season_medians,
                         past_names) -> dict:
        """The code, title and part this file deserves, by evidence.

        The library's season and episode are the starting point.  The name is
        then read: a segment letter and a part number are kept; a name that
        claims two episodes, or whose title is another episode's in the same
        season, is weighed against the catalogue's episode list and runtimes
        -- and where the catalogue cannot settle it, the file is held rather
        than guessed at.
        """
        fields = match_filename.split_episode_name(stem)
        season = row["season_number"]
        episode = int(row["episode_number"])
        library_title = str(row["episode_title"] or "")
        res = {"season": season, "episode": episode, "episode_end": None,
               "segment": fields["segment"], "part": fields["part"],
               "title": library_title, "reason": "", "held": "",
               "hold_double": False}
        # The library's own `part_number` is not used: the matcher reads it
        # off a `Part 1` in the title, which the title still carries, and
        # `Lupin the Third Part 1` is a series, not a part.
        tail = fields["tail"]
        if not fields["code"]:
            tail = match_filename.fallback_tail(stem, title)

        def cat(e):
            return catalogue.get((int(season), int(e))) if season is not None else None

        # A segment is half an episode with its own name; the library's one
        # title is for the whole, so the half keeps what it was called.
        if res["segment"]:
            res["title"] = tail or library_title
            return res

        # ---- the name says another episode: by its title
        duration = float(row["duration_s"] or 0) / 60.0
        median = season_medians.get(season)
        evidence_tail = tail
        if library_title and match_filename.title_key(tail) == \
                match_filename.title_key(library_title):
            # The name and the library agree.  What the file was called
            # before this program touched it is asked ONLY when the file is
            # not the length the catalogue gives this episode -- `S04E03 -
            # Terror Tales of the Park II` at eleven minutes, on an episode
            # the catalogue runs twenty-three, was `Starter Pack` before a
            # press corrected the title and left the code.  A file that fits
            # its episode is that episode, whatever it was once called.
            evidence_tail = ""
            here = cat(episode)
            r_here = here[1] if here else None
            if duration and r_here and abs(duration - r_here) > RUNTIME_SLACK * r_here:
                for old in past_names.get(int(row["file_id"]), []):
                    old = old.rsplit("/", 1)[-1]
                    old_tail = match_filename.split_episode_name(os.path.splitext(old)[0])["tail"]
                    if old_tail and match_filename.title_key(old_tail) != \
                            match_filename.title_key(library_title):
                        evidence_tail = old_tail
                        break
        named = []
        if evidence_tail and season is not None and catalogue:
            key = match_filename.title_key(evidence_tail)
            if key:
                named = sorted(e for (s, e), (t, _r) in catalogue.items()
                               if s == int(season) and match_filename.title_key(t) == key)
            if len(named) > 1 and not fields["double"]:
                # `Deoxys Crisis!! Part 2` names one of two parts, not both
                exact = match_filename.title_key(evidence_tail, keep_part=True)
                narrowed = [e for e in named if match_filename.title_key(
                    catalogue[(int(season), e)][0], keep_part=True) == exact]
                if len(narrowed) == 1:
                    named = narrowed

        if fields["double"]:
            first = named[0] if named else episode
            r1 = (cat(first) or ("", None))[1]
            r2 = (cat(first + 1) or ("", None))[1]
            cat_runtimes = [r for (s, _e), (_t, r) in catalogue.items()
                            if season is not None and s == int(season) and r]
            cat_median = _median(cat_runtimes)
            verdict = self._double_verdict(duration, r1, r2, median, cat_median,
                                           second_exists=cat(first + 1) is not None)
            if verdict == "single":
                res["episode"] = first
                res["title"] = (cat(first) or (library_title or tail, None))[0] or tail
                res["reason"] = "one episode: the catalogue runs E%02d %s min" % (
                    first, ("%d" % r1) if r1 else "as long as this file")
            elif verdict == "double":
                res["episode"], res["episode_end"] = first, first + 1
                t1 = (cat(first) or ("", None))[0]
                t2 = (cat(first + 1) or ("", None))[0]
                res["title"] = match_filename.double_title(t1, t2) or tail
                res["reason"] = "two episodes: %s" % (
                    ("%d + %d min" % (r1, r2)) if r1 and r2
                    else "twice the season's usual length")
            else:
                res["hold_double"] = True
                res["reason"] = "the catalogue cannot say whether this is one episode or two"
            return res

        if len(named) == 1 and named[0] != episode:
            # The name's title is another episode's.  Take it when the file
            # is that episode's length -- or is a part, which has no length
            # to test -- and say so on the row.
            other = named[0]
            r = (cat(other) or ("", None))[1]
            fits = (res["part"] is not None
                    or (r and abs(duration - r) <= RUNTIME_SLACK * r)
                    or (not r and median and abs(duration - median) <= RUNTIME_SLACK * median)
                    or not duration)
            if fits:
                res["episode"] = other
                res["title"] = (cat(other) or ("", None))[0] or evidence_tail
                res["reason"] = "its name is the title of E%02d — %s" % (
                    other, res["title"])
                return res

        if not res["title"]:
            res["title"] = tail
        if not res["title"]:
            # The never-lose rule, backwards: what was it called before?
            for old in past_names.get(int(row["file_id"]), []):
                old_stem = os.path.splitext(old.rsplit("/", 1)[-1])[0]
                old_fields = match_filename.split_episode_name(old_stem)
                old_tail = old_fields["tail"] or (
                    match_filename.fallback_tail(old_stem, title)
                    if not old_fields["code"] else "")
                if old_tail:
                    res["title"] = old_tail
                    res["reason"] = "its title, from the rename log"
                    break
        return res

    @staticmethod
    def _double_verdict(duration, r1, r2, file_median, cat_median,
                        second_exists: bool) -> str:
        """``single`` | ``double`` | ``hold`` for a file named for two episodes."""
        if not duration:
            return "hold"
        # The catalogue itself calls E1 a long one: the file is E1 alone.
        if r1 and cat_median and r1 >= LONG_EPISODE * cat_median:
            return "single"
        if r1 and abs(duration - r1) <= 0.15 * r1 and not (
                file_median and duration >= DOUBLE_FILE * file_median):
            return "single"
        if second_exists and r1 and r2 and abs(duration - (r1 + r2)) <= RUNTIME_SLACK * (r1 + r2):
            return "double"
        if second_exists and file_median and duration >= DOUBLE_FILE * file_median:
            return "double"
        if r1 and abs(duration - r1) <= RUNTIME_SLACK * r1:
            return "single"
        if file_median and abs(duration - file_median) <= RUNTIME_SLACK * file_median:
            return "single"
        return "hold"

    @staticmethod
    def _numbers_straight(catalogue: dict) -> bool:
        """Does the catalogue number this series' episodes straight through,
        so that the number alone names the episode?  True for a catalogue
        with one season, or with seasons whose numbers never restart."""
        seasons: dict = {}
        for (s, e) in catalogue:
            if s is not None and int(s) > 0:
                seasons.setdefault(int(s), set()).add(int(e))
        if not seasons:
            return False
        ordered = sorted(seasons)
        if len(ordered) == 1:
            return True
        return all(min(seasons[b]) > max(seasons[a])
                   for a, b in zip(ordered, ordered[1:]))

    @staticmethod
    def _household_straight(housed, resolved) -> bool:
        """And does the HOUSEHOLD?  Read off the folders whose name says
        their season: *Bee and PuppyCat*'s `Season 01` and `Season 02` both
        hold 1-10, so its S02E01 is not its S01E01 whatever the catalogue's
        one season says.  Folders that say no season -- the uncropped One
        Piece copies -- do not count, which is the point."""
        ranges: dict = {}
        for row, rel in housed:
            res = resolved.get(int(row["file_id"]))
            if res is None or res["season"] is None:
                continue
            name = rel.rsplit("/", 2)[-2] if rel.count("/") >= 1 else ""
            m = match_filename._SEASON_WORD_RE.search(name)
            if m is None or int(re.sub(r"\D", "", m.group(0))) != int(res["season"]):
                continue
            e = int(res["episode"])
            lo, hi = ranges.get(int(res["season"]), (e, e))
            ranges[int(res["season"])] = (min(lo, e), max(hi, e))
        seasons = sorted(ranges)
        return all(ranges[b][0] > ranges[a][1] for a, b in zip(seasons, seasons[1:]))

    # ---- copies ------------------------------------------------------------
    @staticmethod
    def _prefer_folder(a: str, b: str, title, year, season) -> bool:
        """When two direct children claim one season, the one already in the
        house format keeps the season; then the one whose NAME says that
        season (`Season 01 - East Blue` over `Episode 001-206 Uncropped`);
        otherwise the first by name."""
        house = match_filename.season_folder_name(title, year, season)
        a_name, b_name = a.split("/")[-1], b.split("/")[-1]
        if a_name.startswith(house) != b_name.startswith(house):
            return a_name.startswith(house)

        def says(name):
            m = match_filename._SEASON_WORD_RE.search(name)
            return bool(m) and int(re.sub(r"\D", "", m.group(0))) == int(season)
        if says(a_name) != says(b_name):
            return says(a_name)
        return a_name.lower() < b_name.lower()

    def _tell_copies_apart(self, group, series_folder, season_folder_of, title):
        """Two files, one code: a primary keeps the plain name, every other
        copy is tagged with where the household kept it -- or all are held
        when the household never wrote the difference down."""
        season = group[0][2]["season"]
        home_folder = season_folder_of.get(season)

        def rank(g):
            row, rel, _res = g
            folder = rel.rsplit("/", 1)[0]
            stem = os.path.splitext(rel.rsplit("/", 1)[-1])[0]
            tagged = bool(match_filename.variant_tag(
                "" if folder == home_folder else folder.split("/")[-1], stem, title))
            res_rank = {"2160p": 4, "1080p": 3, "720p": 2, "sd": 1}.get(
                str(row["resolution_class"] or ""), 0)
            return (folder == home_folder, not tagged, res_rank, -int(row["file_id"]))

        ordered = sorted(group, key=rank, reverse=True)
        primary = ordered[0]
        tags = {}
        ok = True
        for row, rel, res in ordered[1:]:
            folder = rel.rsplit("/", 1)[0]
            stem = os.path.splitext(rel.rsplit("/", 1)[-1])[0]
            tag = match_filename.variant_tag(
                "" if folder == primary[1].rsplit("/", 1)[0] else folder.split("/")[-1],
                stem, title)
            if not tag or not match_filename._RELEASE_JUNK_RE.search(tag) \
                    or tag.lower() in tags:
                # The household wrote nothing down, but the picture may say
                # it: another crop, or another resolution (§9.7d).
                tag = match_versions.difference(primary[0], row)
            if not tag or tag.lower() in tags:
                ok = False
                break
            tags[tag.lower()] = res
            res["variant"] = tag
        if not ok:
            for row, _rel, res in group:
                # Only what could stand in for another is held.  A cropped or
                # a lower copy beside two identical ones is not the finding.
                others = [g[0] for g in group if g[0] is not row]
                if all(match_versions.difference(o, row) for o in others):
                    if res is not primary[2] and not res.get("variant"):
                        res["variant"] = match_versions.difference(
                            primary[0], row)
                    continue
                res["held"] = "two files, one episode"
                res.pop("variant", None)

    @staticmethod
    def _plain_arc(arc: str) -> str:
        """An arc borrowed from a SERIES folder's name is taken only when it
        reads as one: plain words, no underscores, no OVA/ONA tag.  `[1991-
        1992] Kekko Kamen_穴光假面(けっこう仮面)_OVA` says a great deal, none of
        it an arc."""
        if not arc or "_" in arc or not re.search(r"[A-Za-z]", arc):
            return ""
        if re.search(r"\b(?:ova|ona|oad|specials?)\b", arc, re.I):
            return ""
        if re.search(r"[^\x00-\x7f\u00c0-\u024f]", arc):
            return ""
        return arc

    # ---- where an arc comes from -------------------------------------------
    @staticmethod
    def _arc_for(rel: str, title: str, in_place: bool, series_folder: str) -> str:
        """The arc a new season folder is named for: the deepest folder on
        the file's path that says one, so `Season 20 - Wano Country` and
        `Sword Art Online - Alicization · 2018` both survive the move."""
        chain = rel.split("/")[:-1]
        for name in reversed(chain):
            if in_place and name == series_folder:
                break
            arc = match_filename.arc_of_folder(name, title)
            if arc:
                return arc
        return ""

    def _extra_rows(self, row, rel, series_folder, head, title, year, root,
                    in_place, span_seasons, creates, season=None):
        """Every extra goes to `Show · Year - Season 00`.  Its name is kept --
        and gains `Season nn - ` in front when the series' extras come from
        more than one season, because seven seasons' `Deleted Scenes D1.mkv`
        cannot share a folder and, once moved, could never say again which
        season they were from."""
        folder, name = rel.rsplit("/", 1)
        target_folder = "%s/%s" % (series_folder, match_filename.season_folder_name(
            title, year, EXTRAS_SEASON))
        target = name
        if season is None:
            season = row["season_number"]
        if span_seasons and season not in (None, EXTRAS_SEASON) \
                and not _SEASON_IN_NAME_RE.match(name):
            target = "Season %02d - %s" % (int(season), name)
        new_rel = "%s/%s" % (target_folder, target)
        if new_rel == rel:
            return []
        if folder == target_folder:
            kind = "an extra gains its season"
        elif not in_place:
            kind = "a series gets its own folder"
        else:
            kind = "extras to Season 00"
        if folder != target_folder:
            creates.setdefault(target_folder, 0)
            creates[target_folder] += 1
        return [TvChange(
            scope="file", change_kind=kind,
            tconst=str(row["tconst"]), title_text=title, year=year,
            root_id=str(row["root_id"]), root_path=root,
            file_id=int(row["file_id"]), old_rel=rel, new_rel=new_rel,
            current_name=name, target_name=target,
            reason=("from %s" % folder.split("/")[-1]) if folder != target_folder
            else "season %d" % int(season),
            size_bytes=row["size_bytes"],
            resolution_class=row["resolution_class"],
            ticked=kind in match_filename.TV_TICKED_BY_DEFAULT,
            segments=match_filename.diff_segments(name, target))]

    @staticmethod
    def _season_reason(library_season, name_season, rel) -> str:
        if library_season is None or name_season is None:
            return ""
        return ("season %d in the library, S%02d in the name — %s" % (
            int(library_season), int(name_season), rel.split("/")[0]))

    @staticmethod
    def _folder_exists(all_names, root_id, rel_folder) -> bool:
        prefix = rel_folder.lower() + "/"
        return any(n.startswith(prefix) for n in all_names.get(root_id, set()))

    # ------------------------------------------------------------- the writing
    def apply(self, changes, report=None, progress=None) -> dict:
        """One press.  **Create, then files, then folders** -- and undo walks
        it exactly backwards.

        Folder renames go last so that every file row recorded in the batch
        carries the OLD folder prefix: undo restores the folder first and
        those paths are valid again.  It also means the recorded paths never
        depend on the order the files happened to be processed in.

        A file that cannot be moved -- gone, or its target occupied -- is
        skipped and counted, never guessed at; the rest of the batch runs.
        A film crossing to another drive is a copy and a delete, and
        ``progress(done, total)`` is called between files so a window can say
        so.  A folder every file has left is removed afterwards -- only when
        empty, never recursively -- and written down so undo can put it back.
        """
        wanted = [c for c in changes if c.ticked and not c.held]
        result = {"batch_id": "", "renamed": 0, "moved": 0, "folders": 0,
                  "created": 0, "removed": 0, "emptied": 0, "skipped": 0,
                  "reasons": []}
        if not wanted:
            return result
        batch = uuid.uuid4().hex[:12]
        now = local_store.utc_now()
        result["batch_id"] = batch

        def refuse(name, why):
            result["skipped"] += 1
            result["reasons"].append((name, why))
            if report:
                report("%s — %s" % (name, why))

        creates = sorted([c for c in wanted if c.scope == "create"],
                         key=lambda c: c.new_rel.count("/"))
        files = [c for c in wanted if c.scope == "file"]
        # Deepest folder first, so a season folder is renamed before the
        # series folder above it changes the path it sits in.
        folders = sorted([c for c in wanted if c.scope == "folder"],
                         key=lambda c: -c.old_rel.count("/"))
        total = len(creates) + len(files) + len(folders)
        done = 0
        left_behind: set = set()          # (root_id, root_path, old folder)

        con = self.tidy._open_write()
        try:
            for change in creates:
                path = change.target_path()
                if path is None:
                    refuse(change.target_name, "its root folder is not configured")
                elif not path.exists():
                    try:
                        path.mkdir(parents=True, exist_ok=False)
                    except OSError as exc:
                        refuse(change.target_name, str(exc))
                    else:
                        con.execute(
                            "INSERT INTO local_folder_change (batch_id, root_id,"
                            " change_kind, old_rel_path, new_rel_path, changed_at)"
                            " VALUES (?,?,?,?,?,?)",
                            (batch, change.root_id, "create", None,
                             change.new_rel, now))
                        con.commit()
                        result["created"] += 1
                done += 1
                if progress:
                    progress(done, total)

            for change in files:
                source, target = change.source_path(), change.target_path()
                if change.removes:
                    why = self._remove_copy(con, change, source, target, batch, now)
                    if why:
                        refuse(change.current_name, why)
                    else:
                        result["removed"] += 1
                        if "/" in change.old_rel:
                            left_behind.add((change.root_id, change.root_path,
                                             change.old_rel.rsplit("/", 1)[0]))
                    done += 1
                    if progress:
                        progress(done, total)
                    continue
                why = TidyNames._refuse(source, target)
                if not why and not target.parent.exists():
                    why = "its folder does not exist"
                if not why:
                    why = TidyNames._refuse_in_library(
                        con, change.new_root_id or change.root_id,
                        change.new_rel, change.file_id)
                if why:
                    refuse(change.current_name, why)
                    done += 1
                    continue
                try:
                    if change.new_root_id:
                        self._move_across(source, target)
                    else:
                        os.replace(source, target)
                except OSError as exc:
                    refuse(change.current_name, str(exc))
                    done += 1
                    continue
                try:
                    TidyNames._drop_ghost(
                        con, change.new_root_id or change.root_id,
                        change.new_rel, change.file_id)
                    con.execute(
                        "INSERT INTO local_rename (batch_id, file_id, root_id,"
                        " old_rel_path, new_rel_path, renamed_at, new_root_id)"
                        " VALUES (?,?,?,?,?,?,?)",
                        (batch, change.file_id, change.root_id, change.old_rel,
                         change.new_rel, now, change.new_root_id or None))
                    con.execute(
                        "UPDATE local_file SET root_id = ?, rel_path = ?,"
                        " file_name = ? WHERE file_id = ?",
                        (change.new_root_id or change.root_id, change.new_rel,
                         change.target_name, change.file_id))
                    con.commit()
                except sqlite3.Error as exc:
                    # ``TidyNames.apply``'s net, for the same reason: a file
                    # the disk moved and the library would not follow goes
                    # back where it was.  Across drives that is a second copy
                    # — ``_move_across`` in reverse, and it may take a while.
                    con.rollback()
                    try:
                        if change.new_root_id:
                            self._move_across(target, source)
                        else:
                            TidyNames._put_back(target, source)
                    except OSError:
                        pass
                    refuse(change.current_name, str(exc))
                    done += 1
                    continue
                if change.moves:
                    result["moved"] += 1
                    if "/" in change.old_rel:
                        left_behind.add((change.root_id, change.root_path,
                                         change.old_rel.rsplit("/", 1)[0]))
                else:
                    result["renamed"] += 1
                done += 1
                if progress:
                    progress(done, total)

            # ---- folders every file has left, deepest first, empty only --
            # before the folder renames, while the paths the files left are
            # still the paths on disk.  A pin on an emptied folder follows
            # its files now, so the renames below carry it with everything
            # else under them.
            result["emptied"] = self._sweep_empty(con, left_behind, batch, now)
            self._rekey_pins(con, batch, now)

            for change in folders:
                source, target = change.source_path(), change.target_path()
                why = TidyNames._refuse(source, target)
                if why:
                    refuse(change.current_name, why)
                    done += 1
                    continue
                try:
                    os.replace(source, target)
                except OSError as exc:
                    refuse(change.current_name, str(exc))
                    done += 1
                    continue
                con.execute(
                    "INSERT INTO local_folder_change (batch_id, root_id,"
                    " change_kind, old_rel_path, new_rel_path, changed_at)"
                    " VALUES (?,?,?,?,?,?)",
                    (batch, change.root_id, "rename", change.old_rel,
                     change.new_rel, now))
                self._repoint_folder(con, change.root_id, change.old_rel,
                                     change.new_rel)
                con.commit()
                result["folders"] += 1
                done += 1
                if progress:
                    progress(done, total)

            self._settle_season_pins(con, batch, now)
        finally:
            con.close()
        return result

    @staticmethod
    def _move_across(source, target) -> None:
        """A move to another drive is a copy and a delete.  When either half
        fails with the source still there, the target is removed again —
        whatever its size.

        Until 2026-09-05 the cleanup ran only when the sizes MATCHED, which
        is the delete-after-a-complete-copy failure alone; that was the
        state the first press left *The End of Evangelion* in.  A copy that
        stopped short — destination full, a drive that dropped, FAT32's 4 GB
        line — left a truncated file under the house name, and every later
        press refused the move because "something else is already called
        that", with the real cause invisible.  The source is untouched in
        both cases, and that is what makes removing the target safe: the
        library never learned the new name, so nothing points at it.
        """
        try:
            shutil.move(str(source), str(target))
        except OSError:
            try:
                if Path(target).exists() and Path(source).exists():
                    os.remove(target)
            except OSError:
                pass
            raise

    def _remove_copy(self, con, change, source, target, batch, now) -> str:
        """`already in the film archive`: the copy stays, the source goes --
        after the two are measured against each other one more time, on
        disk, at the moment it happens.  Logged as a rename whose new path
        is the copy's, so undo can copy it back."""
        if source is None or target is None:
            return "its root folder is not configured"
        if not source.exists():
            return "it is not where the library says it is"
        if not target.exists():
            return "the copy it was to yield to is not there"
        try:
            if source.stat().st_size != target.stat().st_size:
                return "the copy is not the same size any more"
            os.remove(source)
        except OSError as exc:
            return str(exc)
        con.execute(
            "INSERT INTO local_rename (batch_id, file_id, root_id,"
            " old_rel_path, new_rel_path, renamed_at, new_root_id, rename_kind)"
            " VALUES (?,?,?,?,?,?,?,'remove')",
            (batch, change.file_id, change.root_id, change.old_rel,
             change.new_rel, now, change.new_root_id or None))
        con.execute(
            "UPDATE local_file SET presence = 'missing', missing_since = ?"
            " WHERE file_id = ?", (now, change.file_id))
        con.commit()
        return ""

    def _sweep_empty(self, con, left_behind, batch, now) -> int:
        """Remove the folders this press emptied, deepest first, up to but
        never including the root, and write each one down.  Every folder a
        file left and every folder above it is a candidate; deepest first
        means a parent is tried only after all its children were."""
        candidates: dict = {}
        for root_id, root_path, folder in left_behind:
            parts = folder.split("/")
            while parts:
                candidates[(root_id, "/".join(parts))] = root_path
                parts.pop()
        removed = 0
        for (root_id, rel), root_path in sorted(candidates.items(),
                                                key=lambda kv: -kv[0][1].count("/")):
            path = _join(root_path, rel)
            if path is None or not path.is_dir():
                continue
            try:
                if any(path.iterdir()):
                    continue
                path.rmdir()
            except OSError:
                continue
            con.execute(
                "INSERT INTO local_folder_change (batch_id, root_id,"
                " change_kind, old_rel_path, new_rel_path, changed_at)"
                " VALUES (?,?,?,?,?,?)",
                (batch, root_id, "remove", rel, rel, now))
            con.commit()
            removed += 1
        return removed

    def _pin_moved(self, con, lib, batch, now, root_id, old_key, old_season,
                   new_key, new_season) -> None:
        """One pin re-keyed, on both sides of the seam and written down so
        undo can put the key -- and the season it carried -- back."""
        if lib.execute("SELECT 1 FROM matched_pin WHERE pin_scope = 'folder'"
                       " AND pin_key = ?", (new_key,)).fetchone():
            lib.execute("DELETE FROM matched_pin WHERE pin_scope = 'folder'"
                        " AND pin_key = ?", (old_key,))
        else:
            lib.execute("UPDATE matched_pin SET pin_key = ?, pin_season = ?"
                        " WHERE pin_scope = 'folder' AND pin_key = ?",
                        (new_key, new_season, old_key))
        con.execute(
            "INSERT INTO local_folder_change (batch_id, root_id, change_kind,"
            " old_rel_path, new_rel_path, changed_at) VALUES (?,?,?,?,?,?)",
            (batch, root_id, "pin",
             "%s\x1f%s" % (old_key, "" if old_season is None else int(old_season)),
             new_key, now))
        con.commit()
        self._pin_moves[old_key] = new_key

    def _settle_season_pins(self, con, batch, now) -> None:
        """A season pin whose folder now holds that season INSIDE a child
        folder moves down onto the child.  `Haikyuu!! To The Top · 2020`
        was pinned to season 4; renamed to `Haikyuu!! · 2014`, with its
        files in `Haikyuu!! · 2014 - Season 04 - To The Top` beneath it, a
        season pin on the series folder would make the next Match call every
        Haikyuu!! file season 4.  The pin follows the files down."""
        try:
            lib = sqlite3.connect(str(self.tidy.matched_db()), timeout=10)
        except sqlite3.Error:
            return
        try:
            pins = lib.execute("SELECT pin_key, pin_season FROM matched_pin"
                               " WHERE pin_scope = 'folder'"
                               " AND pin_season IS NOT NULL").fetchall()
            for key, season in pins:
                key = str(key)
                root_id, _slash, folder = key.partition("/")
                if not folder:
                    continue
                children = {str(r[0])[len(folder) + 1:].split("/")[0]
                            for r in con.execute(
                                "SELECT rel_path FROM local_file"
                                " WHERE root_id = ? AND presence = 'present'"
                                " AND substr(rel_path, 1, ?) = ?",
                                (root_id, len(folder) + 1, folder + "/"))}
                children = {c for c in children if c}
                if len(children) != 1:
                    continue
                child = next(iter(children))
                child_rel = "%s/%s" % (folder, child)
                # the child must be a folder, not a lone file at the top
                if not con.execute(
                        "SELECT 1 FROM local_file WHERE root_id = ?"
                        " AND substr(rel_path, 1, ?) = ? LIMIT 1",
                        (root_id, len(child_rel) + 1, child_rel + "/")).fetchone():
                    continue
                self._pin_moved(con, lib, batch, now, root_id, key, season,
                                "%s/%s" % (root_id, child_rel), season)
            lib.commit()
        except sqlite3.Error:
            pass
        finally:
            lib.close()

    def _rekey_pins(self, con, batch, now) -> None:
        """A folder pin whose folder this press emptied follows its files.

        A pin answers *which title*; it was keyed by a folder because that
        is where the files were.  When every file has moved into one new
        folder the key moves with them; when they spread over several, the
        key becomes the folder they share and the pinned season -- which
        cannot be true of a whole series folder -- is dropped, because the
        season folders they now sit in say their season by name.
        """
        moved = con.execute(
            "SELECT root_id, old_rel_path, new_rel_path FROM local_rename"
            " WHERE batch_id = ? AND (new_root_id IS NULL OR new_root_id = root_id)",
            (batch,)).fetchall()
        removed = {(str(r[0]), str(r[1])) for r in con.execute(
            "SELECT root_id, old_rel_path FROM local_folder_change"
            " WHERE batch_id = ? AND change_kind = 'remove'", (batch,))}
        if not removed or not moved:
            return
        try:
            lib = sqlite3.connect(str(self.tidy.matched_db()), timeout=10)
        except sqlite3.Error:
            return
        try:
            pins = lib.execute("SELECT pin_key, pin_season FROM matched_pin"
                               " WHERE pin_scope = 'folder'").fetchall()
            for key, season in pins:
                key = str(key)
                root_id, _slash, folder = key.partition("/")
                if (root_id, folder) not in removed:
                    continue
                dests = {str(r[2]).rsplit("/", 1)[0] for r in moved
                         if str(r[0]) == root_id
                         and (str(r[1]).startswith(folder + "/"))}
                if not dests:
                    continue
                if len(dests) == 1:
                    new_folder, new_season = next(iter(dests)), season
                else:
                    new_folder, new_season = _common_folder(dests), None
                if not new_folder:
                    continue
                new_key = "%s/%s" % (root_id, new_folder)
                self._pin_moved(con, lib, batch, now, root_id, key, season,
                                new_key, new_season)
            lib.commit()
        except sqlite3.Error:
            pass
        finally:
            lib.close()

    def _repoint_folder(self, con, root_id, old_rel, new_rel) -> None:
        """Every path under the folder, in the library AND in the decisions.

        `matched_pin` and `matched_dismissal` key folders by
        ``"<root_id>/<folder>"`` (`write.folder_pin_key`), so a folder rename
        that left them alone would orphan every pin under it -- `Naruto
        Shippuden/NC` pinned to the series would stop governing anything the
        moment `Naruto Shippuden` became `Naruto - Shippuden · 2007`.  The
        rewrite is a prefix rewrite in both files, in the same step as the
        disk.
        """
        con.execute(
            "UPDATE local_file SET rel_path = ? || substr(rel_path, ?)"
            " WHERE root_id = ? AND substr(rel_path, 1, ?) = ?",
            (new_rel, len(old_rel) + 1, root_id, len(old_rel) + 1, old_rel + "/"))
        try:
            lib = sqlite3.connect(str(self.tidy.matched_db()), timeout=10)
        except sqlite3.Error:
            return
        try:
            old_key, new_key = "%s/%s" % (root_id, old_rel), "%s/%s" % (root_id, new_rel)
            for table, scope, key in (("matched_pin", "pin_scope", "pin_key"),
                                      ("matched_dismissal", "dismiss_scope",
                                       "dismiss_key")):
                lib.execute(
                    f"UPDATE {table} SET {key} = ? || substr({key}, ?)"
                    f" WHERE {scope} = 'folder' AND"
                    f" ({key} = ? OR substr({key}, 1, ?) = ?)",
                    (new_key, len(old_key) + 1, old_key, len(old_key) + 1,
                     old_key + "/"))
            lib.commit()
        except sqlite3.Error:
            pass
        finally:
            lib.close()

    # ---------------------------------------------------------------- the undo
    def batches(self, limit: int = 12) -> list:
        """Presses of either mode, newest first -- a folder-only batch counts."""
        try:
            con = self.tidy._open_write()
        except sqlite3.Error:
            return []
        try:
            rows = con.execute(
                "SELECT batch_id, MAX(at) AS at, SUM(n) AS n, SUM(undone) AS undone"
                "  FROM (SELECT batch_id, MAX(renamed_at) AS at, COUNT(*) AS n,"
                "               SUM(undone_at IS NOT NULL) AS undone"
                "          FROM local_rename GROUP BY batch_id"
                "        UNION ALL"
                "        SELECT batch_id, MAX(changed_at), COUNT(*),"
                "               SUM(undone_at IS NOT NULL)"
                "          FROM local_folder_change GROUP BY batch_id)"
                " GROUP BY batch_id ORDER BY at DESC LIMIT ?", (limit,)).fetchall()
            return [RenameBatch(batch_id=str(r["batch_id"]),
                                renamed_at=str(r["at"] or ""),
                                file_count=int(r["n"] or 0),
                                undone=bool(r["undone"] and r["undone"] == r["n"]))
                    for r in rows]
        except sqlite3.Error:
            return []
        finally:
            con.close()

    def last_batch(self):
        return next((b for b in self.batches() if not b.undone), None)

    def undo_batch(self, batch_id: str, report=None) -> dict:
        """Removed folders back first, then folder renames, then files, then
        created folders removed -- and only when empty, never recursively."""
        result = {"restored": 0, "skipped": 0, "reasons": []}
        con = self.tidy._open_write()
        try:
            roots = {str(r[0]): str(r[1] or "") for r in con.execute(
                "SELECT root_id, root_path FROM local_root")}
            now = local_store.utc_now()

            def refuse(name, why):
                result["skipped"] += 1
                result["reasons"].append((name, why))
                if report:
                    report("%s — %s" % (name, why))

            # pins this press re-keyed, back where they were
            pin_rows = con.execute(
                "SELECT change_id, old_rel_path, new_rel_path"
                "  FROM local_folder_change WHERE batch_id = ?"
                "   AND change_kind = 'pin' AND undone_at IS NULL"
                " ORDER BY change_id DESC", (batch_id,)).fetchall()
            if pin_rows:
                try:
                    lib = sqlite3.connect(str(self.tidy.matched_db()), timeout=10)
                except sqlite3.Error:
                    lib = None
                if lib is not None:
                    try:
                        for row in pin_rows:
                            old_key, _sep, season = str(row["old_rel_path"]).partition("\x1f")
                            lib.execute(
                                "UPDATE matched_pin SET pin_key = ?, pin_season = ?"
                                " WHERE pin_scope = 'folder' AND pin_key = ?",
                                (old_key, int(season) if season else None,
                                 str(row["new_rel_path"])))
                            con.execute("UPDATE local_folder_change SET undone_at = ?"
                                        " WHERE change_id = ?", (now, row["change_id"]))
                        lib.commit()
                        con.commit()
                    except sqlite3.Error:
                        pass
                    finally:
                        lib.close()

            # folder renames, newest first (the series folder was renamed
            # after its season folders, so it goes back first)
            for row in con.execute(
                    "SELECT change_id, root_id, old_rel_path, new_rel_path"
                    "  FROM local_folder_change WHERE batch_id = ?"
                    "   AND change_kind = 'rename' AND undone_at IS NULL"
                    " ORDER BY change_id DESC", (batch_id,)).fetchall():
                root = roots.get(str(row["root_id"]), "")
                source = _join(root, row["new_rel_path"])
                target = _join(root, row["old_rel_path"])
                why = TidyNames._refuse(source, target) if root else "root missing"
                if why:
                    refuse(row["new_rel_path"], why)
                    continue
                try:
                    os.replace(source, target)
                except OSError as exc:
                    refuse(row["new_rel_path"], str(exc))
                    continue
                self._repoint_folder(con, str(row["root_id"]),
                                     str(row["new_rel_path"]),
                                     str(row["old_rel_path"]))
                con.execute("UPDATE local_folder_change SET undone_at = ?"
                            " WHERE change_id = ?", (now, row["change_id"]))
                con.commit()
                result["restored"] += 1

            # folders this press emptied and removed, shallowest first
            for row in con.execute(
                    "SELECT change_id, root_id, old_rel_path"
                    "  FROM local_folder_change WHERE batch_id = ?"
                    "   AND change_kind = 'remove' AND undone_at IS NULL"
                    " ORDER BY change_id DESC", (batch_id,)).fetchall():
                path = _join(roots.get(str(row["root_id"]), ""), row["old_rel_path"])
                if path is None:
                    refuse(row["old_rel_path"], "root missing")
                    continue
                try:
                    path.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    refuse(row["old_rel_path"], str(exc))
                    continue
                con.execute("UPDATE local_folder_change SET undone_at = ?"
                            " WHERE change_id = ?", (now, row["change_id"]))
                con.commit()
                result["restored"] += 1

            kinds = local_schema.table_columns(con, "local_rename")
            kind_col = ", rename_kind" if "rename_kind" in kinds else ", NULL AS rename_kind"
            for row in con.execute(
                    "SELECT rename_id, file_id, root_id, new_root_id,"
                    "       old_rel_path, new_rel_path" + kind_col +
                    "  FROM local_rename WHERE batch_id = ? AND undone_at IS NULL"
                    " ORDER BY rename_id DESC", (batch_id,)).fetchall():
                old_root = roots.get(str(row["root_id"]), "")
                new_root = roots.get(str(row["new_root_id"] or row["root_id"]), "")
                source = _join(new_root, row["new_rel_path"])
                target = _join(old_root, row["old_rel_path"])
                if str(row["rename_kind"] or "") == "remove":
                    # the copy is still there; the source is copied back
                    if source is None or target is None or not source.exists():
                        refuse(row["new_rel_path"], "the copy is not there any more")
                        continue
                    if target.exists():
                        refuse(row["old_rel_path"], "something else is already called that")
                        continue
                    try:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(str(source), str(target))
                    except OSError as exc:
                        refuse(row["old_rel_path"], str(exc))
                        continue
                    con.execute("UPDATE local_rename SET undone_at = ?"
                                " WHERE rename_id = ?", (now, row["rename_id"]))
                    con.execute(
                        "UPDATE local_file SET presence = 'present', missing_since = NULL"
                        " WHERE file_id = ?", (int(row["file_id"]),))
                    con.commit()
                    result["restored"] += 1
                    continue
                why = (TidyNames._refuse(source, target)
                       if old_root and new_root else "root missing")
                if why:
                    refuse(row["new_rel_path"], why)
                    continue
                try:
                    if row["new_root_id"]:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        self._move_across(source, target)
                    else:
                        os.replace(source, target)
                except OSError as exc:
                    refuse(row["new_rel_path"], str(exc))
                    continue
                con.execute("UPDATE local_rename SET undone_at = ?"
                            " WHERE rename_id = ?", (now, row["rename_id"]))
                con.execute(
                    "UPDATE local_file SET root_id = ?, rel_path = ?,"
                    " file_name = ? WHERE file_id = ?",
                    (str(row["root_id"]), str(row["old_rel_path"]),
                     str(row["old_rel_path"]).rsplit("/", 1)[-1],
                     int(row["file_id"])))
                con.commit()
                result["restored"] += 1

            for row in con.execute(
                    "SELECT change_id, root_id, new_rel_path"
                    "  FROM local_folder_change WHERE batch_id = ?"
                    "   AND change_kind = 'create' AND undone_at IS NULL"
                    " ORDER BY change_id DESC", (batch_id,)).fetchall():
                path = _join(roots.get(str(row["root_id"]), ""), row["new_rel_path"])
                if path is None or not path.exists():
                    why = "it is not there"
                elif any(path.iterdir()):
                    why = "it is not empty"
                else:
                    why = ""
                if why:
                    refuse(row["new_rel_path"], why)
                    continue
                try:
                    path.rmdir()
                except OSError as exc:
                    refuse(row["new_rel_path"], str(exc))
                    continue
                con.execute("UPDATE local_folder_change SET undone_at = ?"
                            " WHERE change_id = ?", (now, row["change_id"]))
                con.commit()
                result["restored"] += 1
        finally:
            con.close()
        return result
