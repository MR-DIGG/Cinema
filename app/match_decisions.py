"""What Match parked, and what a person decided about it.  ``LAYOUT.md`` §22.

The read-and-write layer behind Window 8.  It is **not** part of `library.py`,
and the split is deliberate: `Library` answers *what do I own* out of
`matched_title` and never writes; this answers *what could Match not place*
out of `matched_unresolved_file`, and it writes the two user-data tables.
`user_log.py` and `user_tags.py` own their files the same way.  The two do not
have to agree about anything -- they read disjoint tables -- so this is not the
"two readers of one file" trap `stills.py` was rewritten to remove.

**A decision is a row in `matched_data.db`; it is not a change to the library.**
Nothing here re-points a title, mints a `matched_title`, or moves a file into a
rail.  It records what a person said, and the next Match reads it before
scoring (`match.write.load_hand_decisions`).  That is what keeps one writer for
the library: writing a placement here would mean duplicating `write_titles` --
its genres, its countries, its episode ids -- in a window.

**Two databases, and the join is the point.**  `matched_unresolved_file` holds
only a `file_id`; every human-readable fact about a parked file -- its name,
its folder, how long it runs -- is in `local_data.db`.  They are ATTACHed
rather than opened twice because the grouping is a query, not a loop over two
result sets; the `local_`/`matched_` prefixes are what make that safe (§16.7).

**Two doors in, and they are not two views of one list.**  `items` reads
`matched_unresolved_file` and answers *what could Match not place*;
`decided_items` reads the two decision tables and answers *what did I tell it*.
The second is not a filter over the first and cannot be: the instant a
decision is applied its file stops being unresolved, so a decided row is
precisely a row `items` can no longer see.  Both return `ParkedItem`, both are
written through the same three verbs, and that is the whole of what they share.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from .local_data import schema as local_schema
from .local_data import store as local_store
from .local_data.match import write as match_write


@dataclass
class ParkedFile:
    """One file Match refused, with everything a person needs to recognise it."""
    file_id: int
    root_id: str = ""
    rel_path: str = ""
    file_name: str = ""
    duration_s: float | None = None
    size_bytes: int | None = None
    resolution_class: str | None = None
    guess_title: str = ""
    guess_year: int | None = None
    guess_kind: str | None = None
    reject_reason: str = ""
    best_score: float = 0.0

    @property
    def folder_parts(self) -> list:
        """The folders above this file, outermost first.  Empty at a root's top."""
        return str(self.rel_path or "").replace("\\", "/").split("/")[:-1]

    @property
    def top_folder(self) -> str:
        """The first path component, or empty for a file at a root's top.

        **What files are GROUPED by -- not what the group is keyed on.**
        Measured on the live library: grouping by immediate parent splits *The
        Adventures of Tin Tin* into three season folders and *The Gifted* into
        two, which is three presses where a person has one thing to say.  The
        key is then narrowed back down to the deepest folder that holds all of
        them -- see `MatchDecisions._narrow`.
        """
        parts = self.folder_parts
        return parts[0] if parts else ""


@dataclass
class ParkedItem:
    """One row of Window 8's left column: a folder, or a file on its own.

    ``item_scope`` is `matched_pin`'s own vocabulary -- ``file`` or ``folder``
    -- so the thing on screen and the thing written to the table are described
    by one word rather than two that have to be kept in step.
    """
    item_scope: str                     # file | folder
    item_key: str                       # the pin_key body, already composed
    label: str
    root_id: str = ""
    #: The folder this item is keyed on, relative to its root.  Empty for a
    #: file item.  Narrowed from the top folder by `MatchDecisions._narrow`.
    folder_rel: str = ""
    #: The TOP folder's name, whatever the key was narrowed to.  **This is
    #: what the suggestions are searched on**, and the two are different
    #: questions: the key decides what a press touches, this decides what the
    #: thing is likely to BE.  `Lucifer/Featurettes` is keyed on the
    #: featurettes and searched as *Lucifer*; searching "Featurettes" returns
    #: films actually called that, which is a real result and a useless one.
    top_label: str = ""
    #: The root's configured path, so the window can print a path a person
    #: recognises.  ``root_id`` is a surrogate ("r2") and deliberately not
    #: path-derived — that is what lets ``--repoint-root`` survive a drive
    #: letter change — so it is exactly the wrong thing to show on screen.
    root_path: str = ""
    files: list[ParkedFile] = field(default_factory=list)
    #: Files under this folder that Match DID place, or that are not parked for
    #: any other reason.  Zero for a file item.  A folder decision reaches them
    #: too -- see `exposure`.
    settled_count: int = 0
    decision: str = ""                  # "" | pinned | dismissed
    decided_tconst: str = ""
    #: Which season of `decided_tconst` this folder is, or ``None`` for "the
    #: filenames already know".  Only ever set on a folder row: a file pinned
    #: on its own carries its season in its own name.
    decided_season: int | None = None
    #: What the LIBRARY calls `decided_tconst`, for a row in the decided list.
    #: Empty on a waiting row, and empty on a decided one whose title the
    #: library does not hold — which is not a missing label but the answer to
    #: a different question, see `decision_applied`.
    decided_title: str = ""
    decided_year: int | None = None
    #: Whether the library on disk already reflects this decision.  False
    #: means the pin is written and the next Match will act on it; there is no
    #: third state, because a decision is either in `matched_title_file` or it
    #: is owed.  **Only `decided_items` sets this** — on a waiting row the
    #: question does not arise, and a default of False there would read as
    #: "not applied yet" about something nobody has decided.
    decision_applied: bool = False

    @property
    def parked_count(self) -> int:
        return len(self.files)

    @property
    def exposure(self) -> int:
        """How many files a decision on this item actually touches.

        **A folder pin is sovereign over every file beneath it**, not just the
        parked ones -- `load_hand_decisions` is read before scoring, which is
        the whole point of a pin.  So the number on the button is this one and
        never `parked_count`: a person pinning a folder that holds a hundred
        parked episodes and two correctly-matched bonus films is re-pointing
        102 files, and the only dishonest thing the window could do is say 100.
        """
        return self.parked_count + self.settled_count

    @property
    def reasons(self) -> dict:
        out: dict = {}
        for parked in self.files:
            out[parked.reject_reason] = out.get(parked.reject_reason, 0) + 1
        return out


class MatchDecisions:
    """Parked files in, pins and dismissals out.  One object per window."""

    #: Every table this class names.  `matched_unresolved_file` is not in
    #: `Library.REQUIRED_TABLES` and must not be added there -- a library
    #: without it is perfectly usable, it just has nothing to resolve.
    REQUIRED_TABLES = ("matched_unresolved_file",)

    def __init__(self, data_dir=None) -> None:
        # The seam `Library` and `ManageDataWindow` both take, for the reason
        # `Library` gives: without it the smoke test reads whichever library
        # the person running it happens to have on disk.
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
    def _open_write(self) -> sqlite3.Connection:
        """Read-write on the LIVE library, with the user tables ensured.

        A library built before this feature has no `matched_dismissal`, and a
        person cannot be asked to run Match before they are allowed to fix what
        Match got wrong.  The two `CREATE TABLE IF NOT EXISTS` are the only
        writes this class makes to anything derived, and they add rather than
        change -- the next Match carries both tables forward and rebuilds
        everything else.
        """
        con = sqlite3.connect(str(self.matched_db()), timeout=10)
        con.row_factory = sqlite3.Row
        con.executescript(local_schema.MATCHED_USER_SQL)
        # `CREATE TABLE IF NOT EXISTS` adds a missing table and never a missing
        # column, so a library built before `pin_season` keeps the old shape
        # for ever unless something says so out loud.
        local_schema.ensure_columns(con, "matched_pin",
                                    {"pin_season": "INTEGER"})
        con.commit()
        return con

    def _open_read(self) -> sqlite3.Connection:
        con = sqlite3.connect(f"file:{self.matched_db()}?mode=ro", uri=True,
                              timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("ATTACH DATABASE ? AS loc",
                    (f"file:{self.local_db()}?mode=ro",))
        return con

    # ----------------------------------------------------------------- the way in
    def items(self) -> list[ParkedItem]:
        """Every decision waiting, folders first and biggest first.

        Ordering is by how much a press is worth, and it is not decoration:
        273 parked files in the live library are 91 items, and six of those
        items are 188 of the files.  A list sorted by path would bury them.
        """
        self._error = ""
        self._available = False
        try:
            con = self._open_read()
        except sqlite3.Error as exc:
            self._error = str(exc)
            return []
        try:
            rows = con.execute(
                "SELECT u.file_id, u.guess_title, u.guess_year, u.guess_kind,"
                "       u.reject_reason, u.best_score,"
                "       f.root_id, f.rel_path, f.file_name, f.duration_s,"
                "       f.size_bytes, f.resolution_class"
                "  FROM matched_unresolved_file u"
                "  JOIN loc.local_file f ON f.file_id = u.file_id"
                " ORDER BY f.root_id, f.rel_path").fetchall()
            self._available = True
            decisions = self._decisions(con)
            folder_totals = self._folder_totals(con)
            roots = {str(r[0]): str(r[1] or "") for r in con.execute(
                "SELECT root_id, root_path FROM loc.local_root")}
        except sqlite3.Error as exc:
            self._error = str(exc)
            return []
        finally:
            con.close()

        groups: dict[tuple, ParkedItem] = {}
        singles: list[ParkedItem] = []
        for row in rows:
            parked = ParkedFile(
                file_id=int(row["file_id"]), root_id=str(row["root_id"] or ""),
                rel_path=str(row["rel_path"] or ""),
                file_name=str(row["file_name"] or ""),
                duration_s=row["duration_s"], size_bytes=row["size_bytes"],
                resolution_class=row["resolution_class"],
                guess_title=str(row["guess_title"] or ""),
                guess_year=row["guess_year"], guess_kind=row["guess_kind"],
                reject_reason=str(row["reject_reason"] or ""),
                best_score=float(row["best_score"] or 0.0))
            folder = parked.top_folder
            if folder:
                key = (parked.root_id, folder)
                item = groups.get(key)
                if item is None:
                    item = ParkedItem(
                        item_scope="folder",
                        item_key=match_write.folder_pin_key(parked.root_id,
                                                            folder),
                        label=folder, root_id=parked.root_id,
                        folder_rel=folder, top_label=folder,
                        root_path=roots.get(parked.root_id, ""))
                    groups[key] = item
                item.files.append(parked)
            else:
                singles.append(ParkedItem(
                    item_scope="file",
                    item_key=match_write.file_pin_key(parked.file_id),
                    label=parked.file_name or parked.rel_path,
                    root_id=parked.root_id,
                    root_path=roots.get(parked.root_id, ""),
                    files=[parked]))

        for (root_id, _top), item in groups.items():
            self._narrow(item)
            total = folder_totals.get((root_id, item.folder_rel),
                                      item.parked_count)
            item.settled_count = max(0, total - item.parked_count)

        # Biggest first, and ties broken by name rather than by whatever
        # order the paths came back in: a list whose order depends on a SQL
        # sort nobody stated moves rows between sessions for no visible reason.
        ordered = sorted(groups.values(),
                         key=lambda i: (-i.parked_count, i.label.lower()))
        ordered += sorted(singles, key=lambda i: i.label.lower())
        for item in ordered:
            scope, tconst, season = decisions.get(
                f"{item.item_scope}:{item.item_key}", ("", "", None))
            item.decision, item.decided_tconst = scope, tconst
            item.decided_season = season
        return ordered

    # ------------------------------------------------------- the way back in
    def decided_items(self) -> list[ParkedItem]:
        """Every decision on record — whatever Match has since done with it.

        **This reads the two decision tables and never
        `matched_unresolved_file`, which is the whole reason it exists.**  A
        pick that has been through a Match is not unresolved any more, so
        `items()` can never show it again; the pin it wrote is still on disk
        and is re-applied on *every* run, which is exactly why a wrong pick
        keeps coming back.  Until this method there was no way to reach a
        decision after it took effect — `clear` existed and worked, but the
        only door to it was a row in the waiting list.

        Rows come back in the same shape as `items()`, and deliberately so:
        Window 8 draws one row class and writes through one set of verbs, and
        a second `@dataclass` differing by two fields would be two of
        everything for the rest of the window's life.  Three fields are filled
        that a waiting row leaves alone — `decided_title`, `decided_year` and
        `decision_applied` — and `files` is filled from `local_file` rather
        than from the parked table, because these files are not parked.

        The four fields a waiting row carries about *why Match refused it* —
        `guess_title`, `guess_year`, `reject_reason`, `best_score` — stay
        empty here, and the window must not print them.  Match did not refuse
        these files; it placed them, exactly where it was told to.
        """
        self._error = ""
        self._available = False
        try:
            con = self._open_read()
        except sqlite3.Error as exc:
            self._error = str(exc)
            return []
        try:
            decisions = self._decisions(con)
            self._available = True
            if not decisions:
                return []
            roots = {str(r[0]): str(r[1] or "") for r in con.execute(
                "SELECT root_id, root_path FROM loc.local_root")}
            owned = self._files_by_decision(con, set(decisions))
            placed = self._placements(con)
            named = self._title_names(
                con, {row[1] for row in decisions.values() if row[1]})
        except sqlite3.Error as exc:
            self._error = str(exc)
            return []
        finally:
            con.close()

        out: list[ParkedItem] = []
        for key, (verdict, tconst, season) in decisions.items():
            scope, _, body = key.partition(":")
            files = owned.get(key, [])
            item = ParkedItem(item_scope=scope, item_key=body, label=body,
                              files=files, decision=verdict,
                              decided_tconst=tconst, decided_season=season)
            if scope == "folder":
                item.root_id, _, item.folder_rel = body.partition("/")
                # The deepest component, on `_narrow`'s reasoning and with its
                # exception: a bare `Featurettes` names nothing.
                parts = [p for p in item.folder_rel.split("/") if p]
                item.label = parts[-1] if parts else item.folder_rel
                if (len(parts) > 1
                        and parts[0].lower() not in item.label.lower()):
                    item.label = "%s — %s" % (parts[0], item.label)
                item.top_label = parts[0] if parts else item.label
            elif files:
                item.root_id = files[0].root_id
                item.label = files[0].file_name or files[0].rel_path
                item.top_label = item.label
            item.root_path = roots.get(item.root_id, "")
            # `settled_count` is zero and `files` carries the lot: on a waiting
            # row the split says "parked, and also these"; here nothing is
            # parked, so putting every governed file in one list keeps
            # `exposure` — the number the button prints — the same arithmetic
            # in both lists rather than a second one that has to agree.
            title = named.get(tconst)
            if title is not None:
                item.decided_title, item.decided_year = title
            item.decision_applied = self._is_applied(item, placed)
            out.append(item)

        # Folders first and biggest first, matching the waiting list, so the
        # two halves of one window do not sort by different rules.
        folders = sorted((i for i in out if i.item_scope == "folder"),
                         key=lambda i: (-i.exposure, i.label.lower()))
        singles = sorted((i for i in out if i.item_scope != "folder"),
                         key=lambda i: i.label.lower())
        return folders + singles

    @staticmethod
    def _files_by_decision(con: sqlite3.Connection,
                           wanted: set[str]) -> dict[str, list[ParkedFile]]:
        """Present, probed files grouped under the decision that GOVERNS them.

        **Nearest decision wins, by `match.write.decision_keys` and not by a
        second walk written here.**  A file under a pinned series but inside a
        dismissed *Extras* folder belongs on the Extras row: that is what the
        next Match will do with it, and a list that showed it under the series
        would be describing a library that will never exist.

        **A table scan and a Python match, never SQL ``LIKE``.**  A folder
        called ``Mr_ Robot`` makes ``LIKE 'Mr_ Robot/%'`` match ``Mrx Robot/``
        as well — ``_`` is LIKE's single-character wildcard — and underscores
        in folder names are not hypothetical.  `_folder_totals` walks the same
        table the same way for the same reason.
        """
        out: dict[str, list[ParkedFile]] = {key: [] for key in wanted}
        if not wanted:
            return out
        try:
            rows = con.execute(
                "SELECT file_id, root_id, rel_path, file_name, duration_s,"
                "       size_bytes, resolution_class"
                "  FROM loc.local_file"
                " WHERE presence = 'present' AND probe_status = 'ok'"
                " ORDER BY root_id, rel_path")
        except sqlite3.Error:
            return out
        for row in rows:
            root_id = str(row["root_id"] or "")
            rel_path = str(row["rel_path"] or "")
            for key in match_write.decision_keys(int(row["file_id"]),
                                                 root_id, rel_path):
                if key in out:
                    out[key].append(ParkedFile(
                        file_id=int(row["file_id"]), root_id=root_id,
                        rel_path=rel_path,
                        file_name=str(row["file_name"] or ""),
                        duration_s=row["duration_s"],
                        size_bytes=row["size_bytes"],
                        resolution_class=row["resolution_class"]))
                    break
        return out

    @staticmethod
    def _placements(con: sqlite3.Connection) -> dict:
        """``{file_id: tconst}`` — where the library currently holds each file.

        The evidence behind `decision_applied`, and it is asked of
        `matched_title_file` rather than of `matched_title` because a title
        existing is not the same fact as *this file* being under it.  A pin
        moved from one title to another leaves the first title standing for as
        long as anything else points at it.
        """
        out: dict = {}
        try:
            for file_id, tconst in con.execute(
                    "SELECT file_id, tconst FROM matched_title_file"):
                out[int(file_id)] = str(tconst or "")
        except sqlite3.Error:
            return {}
        return out

    @staticmethod
    def _title_names(con: sqlite3.Connection, tconsts: set) -> dict:
        """``{tconst: (title, year)}`` for the ids the LIBRARY holds.

        Absent from this map is the useful answer, not a gap: it means the
        library has no such title, which for a pin means the next Match has
        not run yet.  The window falls back to the catalogue for the label —
        `suggest.Suggester.for_tconst` — because a person needs the name of
        the thing they chose whether or not Match has caught up.
        """
        out: dict = {}
        ids = [t for t in tconsts if t]
        if not ids:
            return out
        try:
            for i in range(0, len(ids), 400):
                chunk = ids[i:i + 400]
                for row in con.execute(
                        "SELECT tconst, title_text, year FROM matched_title"
                        " WHERE tconst IN (%s)" % ",".join("?" * len(chunk)),
                        chunk):
                    out[str(row["tconst"])] = (str(row["title_text"] or ""),
                                               row["year"])
        except sqlite3.Error:
            return {}
        return out

    @staticmethod
    def _is_applied(item: ParkedItem, placed: dict) -> bool:
        """Does the library already do what this decision says?

        A pin is applied when **every** file it governs sits on its title; a
        dismissal when **none** of them sits anywhere.  Both are stated over
        the governed files rather than over a count, because a folder pin that
        placed nine of ten files is not nine-tenths applied — it is wrong, and
        a row that rounded it to "done" would hide the one file that did not
        move.

        A decision governing no files at all is applied: a pin on a folder
        whose files have all been deleted has nothing left to be owed.
        """
        if not item.files:
            return True
        if item.decision == "dismissed":
            return not any(f.file_id in placed for f in item.files)
        if not item.decided_tconst:
            return False
        return all(placed.get(f.file_id) == item.decided_tconst
                   for f in item.files)

    @staticmethod
    def _narrow(item) -> None:
        """Key a folder group on the deepest folder holding ALL its parked files.

        **Measured, and it changes what a press does.**  Under
        ``Grimm · 2011`` the live library has 238 present, probed files and
        102 parked ones, and every parked one is inside
        ``Grimm · 2011 - Extras``; under ``Lucifer`` it is 18 of 115, all in
        ``Featurettes``.  Keying those groups on the top folder would put
        *Match all 238* and *Not a title on 115 files* on the button -- true,
        printed, and still a trap, because the decision a person means is
        about the extras.  Narrowing to the common folder makes the press mean
        what they meant.

        It narrows only where the parked files agree.  *The Adventures of Tin
        Tin*'s 21 are spread across three season folders and *The Gifted*'s 28
        across two, so both stay keyed on the series folder -- which is right,
        and is also what lets a pin there cover a season nobody has ripped yet.
        """
        if item.item_scope != "folder" or not item.files:
            return
        common = item.files[0].folder_parts
        for parked in item.files[1:]:
            parts = parked.folder_parts
            keep = 0
            while (keep < min(len(common), len(parts))
                   and common[keep] == parts[keep]):
                keep += 1
            common = common[:keep]
        if not common:
            return
        item.folder_rel = "/".join(common)
        item.item_key = match_write.folder_pin_key(item.root_id,
                                                   item.folder_rel)
        # The label is the deepest component, not the whole path: a 340 px row
        # elides `Grimm · 2011/Grimm · 2011 - Extras` to nothing useful, and
        # the evidence panel prints the full path beside it anyway.  **Unless
        # the deepest component does not name the thing it is under** — the
        # live library has a `Lucifer/Featurettes`, and a row reading
        # `Featurettes` says nothing about which series it belongs to.  Where
        # the child already carries the parent's name, as Ian's own convention
        # does (`Grimm · 2011 - Extras`), repeating it would be noise.
        item.label = common[-1]
        top = common[0]
        if len(common) > 1 and top.lower() not in item.label.lower():
            item.label = "%s — %s" % (top, item.label)

    @staticmethod
    def _decisions(con: sqlite3.Connection) -> dict:
        """``{"folder:r2/Grimm · 2011": ("pinned", tconst)}`` for THIS item only.

        Exact keys, never the ancestor walk `HandDecisions.decide` does: this
        answers "what did I say about this row", and a folder decision two
        levels up is a different row's answer, not this one's.
        """
        out: dict = {}
        for table, sql, verdict in (
                ("matched_pin",
                 "SELECT pin_scope, pin_key, tconst, pin_season "
                 "FROM matched_pin", "pinned"),
                ("matched_dismissal",
                 "SELECT dismiss_scope, dismiss_key, '', NULL "
                 "FROM matched_dismissal", "dismissed")):
            try:
                for row in con.execute(sql):
                    if verdict == "pinned" and not row[2]:
                        continue
                    out[f"{row[0]}:{row[1]}"] = (verdict, str(row[2] or ""),
                                                 row[3])
            except sqlite3.Error:
                continue
        return out

    @staticmethod
    def _folder_totals(con: sqlite3.Connection) -> dict:
        """Present, probed files under ``(root_id, folder)``, at EVERY depth.

        The denominator behind `ParkedItem.exposure`, counted for every
        ancestor rather than only for top-level folders, because `_narrow` can
        key a group at any depth.  Scoped to the same `presence` /
        `probe_status` filter Match itself selects on, so the number on the
        button is the number of files the next Match will actually consider.
        """
        out: dict = {}
        try:
            rows = con.execute(
                "SELECT root_id, rel_path FROM loc.local_file "
                " WHERE presence = 'present' AND probe_status = 'ok'")
        except sqlite3.Error:
            return out
        for root_id, rel_path in rows:
            parts = str(rel_path or "").replace("\\", "/").split("/")[:-1]
            root = str(root_id or "")
            for depth in range(1, len(parts) + 1):
                key = (root, "/".join(parts[:depth]))
                out[key] = out.get(key, 0) + 1
        return out

    # --------------------------------------------------------------- the writes
    def pin(self, item: ParkedItem, tconst: str, note: str = "",
            season: int | None = None) -> None:
        """Record that this item is that catalogue title.

        A pin **replaces** any dismissal of the same key, and vice versa.  The
        two tables are separate but they answer one question, and a key sitting
        in both would be decided by whichever loop `HandDecisions` ran first --
        a coin toss dressed as data.
        """
        if not tconst:
            return
        con = self._open_write()
        try:
            # A season on a file pin would be inert -- `place_seasons` reads
            # folder keys only -- and an inert value that looks stored is worse
            # than one refused, so it is dropped here rather than written.
            keep_season = (int(season)
                           if season is not None and item.item_scope == "folder"
                           else None)
            con.execute(
                "INSERT OR REPLACE INTO matched_pin "
                "(pin_scope, pin_key, tconst, pin_season, pin_note, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (item.item_scope, item.item_key, str(tconst), keep_season, note,
                 local_store.utc_now()))
            con.execute("DELETE FROM matched_dismissal "
                        " WHERE dismiss_scope = ? AND dismiss_key = ?",
                        (item.item_scope, item.item_key))
            con.commit()
        finally:
            con.close()
        item.decision, item.decided_tconst = "pinned", str(tconst)
        item.decided_season = keep_season

    def dismiss(self, item: ParkedItem, note: str = "") -> None:
        """Record that this item is not a title at all."""
        con = self._open_write()
        try:
            con.execute(
                "INSERT OR REPLACE INTO matched_dismissal "
                "(dismiss_scope, dismiss_key, dismiss_note, created_at) "
                "VALUES (?,?,?,?)",
                (item.item_scope, item.item_key, note, local_store.utc_now()))
            con.execute("DELETE FROM matched_pin "
                        " WHERE pin_scope = ? AND pin_key = ?",
                        (item.item_scope, item.item_key))
            con.commit()
        finally:
            con.close()
        item.decision, item.decided_tconst = "dismissed", ""

    def clear(self, item: ParkedItem) -> None:
        """Undo whichever of the two this item carries."""
        con = self._open_write()
        try:
            con.execute("DELETE FROM matched_pin "
                        " WHERE pin_scope = ? AND pin_key = ?",
                        (item.item_scope, item.item_key))
            con.execute("DELETE FROM matched_dismissal "
                        " WHERE dismiss_scope = ? AND dismiss_key = ?",
                        (item.item_scope, item.item_key))
            con.commit()
        finally:
            con.close()
        item.decision, item.decided_tconst = "", ""

    def owed(self) -> int:
        """How many decisions the library does **not** yet carry out.

        **Not `sum(pending())`, and the difference was a live bug.**  Manage
        Data's band printed "%d waiting for Match" from `pending`, which counts
        every decision ever made — so once Ian had matched 98 files and
        dismissed 8, the band said *106 waiting for Match* for ever, including
        immediately after the Match that applied all of them.  A number that
        never goes down is not a number, it is decoration, and it decorated the
        one line in the window whose whole job is to say whether the library is
        up to date.

        Costs the same pass `items` already makes over `local_file`, so the
        band pays for one scan rather than two.
        """
        return sum(1 for item in self.decided_items()
                   if not item.decision_applied)

    def pending(self) -> tuple[int, int]:
        """``(pins, dismissals)`` **on record** -- every decision there is.

        This is what the next Match will *read*, which is not the same as what
        it will *change*: a pin it has already carried out is read again on
        every run and changes nothing.  For "how much is outstanding", which is
        what a person wants told, use `owed`.
        """
        try:
            con = sqlite3.connect(f"file:{self.matched_db()}?mode=ro",
                                  uri=True, timeout=10)
        except sqlite3.Error:
            return 0, 0
        try:
            pins = dismissals = 0
            try:
                pins = int(con.execute(
                    "SELECT COUNT(*) FROM matched_pin "
                    " WHERE tconst IS NOT NULL").fetchone()[0])
            except sqlite3.Error:
                pins = 0
            try:
                dismissals = int(con.execute(
                    "SELECT COUNT(*) FROM matched_dismissal").fetchone()[0])
            except sqlite3.Error:
                dismissals = 0
            return pins, dismissals
        finally:
            con.close()
