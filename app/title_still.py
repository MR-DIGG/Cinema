"""Which frame is a title's picture — `LAYOUT.md` §24.

**This file holds decisions; `stills.py`'s cache holds pixels.**  That split is
the whole design and every rule below follows from it:

    a record   media_id -> which file, which millisecond, how aimed, who chose
               ~60 bytes, household-wide, never rebuilt, never swept
    the cache  the JPEGs, keyed by file_id, invalidated by probe_signature,
               deletable at any moment because this can rebuild them

The test of whether the split is intact: **"Clear pictures" needs no warning
dialog.**  Delete every frame on disk and the app re-cuts what it needs from
the milliseconds stored here, including the one a person chose by hand.

**Not `matched_data.db`** — Match rebuilds that file and the record would die
with it.  **Not `profiles.json`** — a picture is the household's, not an
account's (2026-08-27), and that file is rewritten whole on every write, which
4,447 rows would make quadratic.  **Not a table in `user_log.db`**, whose every
table is `log_*`: a `title_still` table living in a file called the log is the
ambiguity §16's naming rule exists to prevent.

So: its own small database, beside the others, in the folder
``Open Data Folder.cmd`` opens.  No Qt — this is read on the boot thread and
written from the GUI thread and must not care which.
"""

import sqlite3
from pathlib import Path


def _default_data_dir() -> Path:
    from .local_data.paths import data_dir

    return Path(data_dir(create=False))


def store_path(data_dir=None) -> Path:
    base = Path(data_dir) if data_dir is not None else _default_data_dir()
    return base / "title_still.db"


# ============================================================ the origin ladder
#
# **Who is allowed to overwrite whom, as one integer.**  The sweeper writes at
# rank 0, so it can replace its own guesses — including when the way it guesses
# changes — and can never touch a frame a person chose.  Without this the
# feature has a second half nobody can build: "let the user modify it" becomes
# a mode, a lock, or an exclusion list, and all three are worse than a number.
#
# The names are the *provenance*, not the mechanism, because that is what a
# later reader needs: `picked` says a person chose this moment out of the strip
# even after `MoreMenu` is renamed or the strip is redrawn.

ORIGIN_AUTO = "auto"
ORIGIN_PICKED = "picked"
ORIGIN_CAPTURED = "captured"

ORIGIN_RANK = {ORIGIN_AUTO: 0, ORIGIN_PICKED: 1, ORIGIN_CAPTURED: 2}


def origin_rank(origin: str) -> int:
    """An unknown origin ranks with the sweeper, not above it.

    A forward-compatible file — one written by a later build with a fourth
    origin — must not become unoverwritable here, because the alternative is a
    picture nobody in this build can ever change.
    """
    return ORIGIN_RANK.get(str(origin or ""), 0)


# ================================================================ the outcomes
#
# Why an attempt did not produce a picture, and it is a **kind** rather than a
# count because the three want opposite treatment.  This is the rule that
# decides whether the queue ever drains: unplug the TV drive and 7,000 titles
# fail on every launch for ever unless `UNREACHABLE` is excluded from the
# bookkeeping entirely.

#: The file is not there right now — an unplugged drive, not a broken film.
#: **Never recorded.**  Nothing about the title changed, so recording it would
#: turn a temporary condition into a permanent one.
OUTCOME_UNREACHABLE = "unreachable"
#: ffmpeg ran and produced nothing usable.  Recorded, and not retried until the
#: file's `probe_signature` moves — which is the same key the whole still layer
#: already invalidates on, so this needs no expiry policy and no dates.
OUTCOME_NO_FRAME = "no_frame"
#: It worked.  Recorded so a later sweep can tell "never tried" from "tried".
OUTCOME_OK = "ok"


_SCHEMA = (
    # One row per title.  `media_id` is the primary key and not a surrogate:
    # this table has exactly one fact per title and a second id would be a
    # second thing to keep in step.
    """
    CREATE TABLE IF NOT EXISTS title_still (
        media_id          TEXT    PRIMARY KEY,
        still_file_id     INTEGER NOT NULL,
        still_at_ms       INTEGER NOT NULL,
        still_focus_x     REAL    NOT NULL DEFAULT 0.5,
        still_focus_y     REAL    NOT NULL DEFAULT 0.5,
        still_zoom        REAL    NOT NULL DEFAULT 1.0,
        still_origin      TEXT    NOT NULL DEFAULT 'auto'
    )
    """,
    # Moments this household has said no to.  **On the record side and not in
    # `strip.json`**, which is where the strip's own discard list lives today —
    # that one is inside the cache, so clearing the cache resurrects every
    # frame anybody ever binned.  A refusal is a decision; decisions live here.
    """
    CREATE TABLE IF NOT EXISTS title_still_discard (
        media_id          TEXT    NOT NULL,
        discard_file_id   INTEGER NOT NULL,
        discard_at_ms     INTEGER NOT NULL,
        PRIMARY KEY (media_id, discard_file_id, discard_at_ms)
    )
    """,
    # What the sweeper has already tried, so it does not try for ever.
    # `attempt_signature` is the file's `probe_signature` at the time — a
    # re-encode changes it and the title becomes eligible again, with no
    # timestamp anywhere and no policy to tune.
    """
    CREATE TABLE IF NOT EXISTS title_still_attempt (
        media_id          TEXT    PRIMARY KEY,
        attempt_file_id   INTEGER NOT NULL,
        attempt_signature TEXT    NOT NULL,
        attempt_count     INTEGER NOT NULL DEFAULT 0,
        attempt_outcome   TEXT    NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS title_still_origin"
    " ON title_still (still_origin)",
)


class TitleStillStore:
    """The four verbs the app has over a title's picture, and nothing else.

    Opened once and kept: `sqlite3` connections are cheap but this is read on
    every rail build, and `check_same_thread=False` is deliberate — the boot
    thread fills it and the GUI thread writes it, exactly as
    ``UserLog`` already does.

    **It never deletes a JPEG.**  `stills.py`'s module docstring forbids a
    second deletion authority over the cache and that prohibition is not
    weakened here: clearing a record leaves the pixels alone, and the pixels
    expire on their own key.
    """

    def __init__(self, data_dir=None):
        self._data_dir = data_dir
        self._path = store_path(data_dir)
        self._con = None

    # ------------------------------------------------------------- lifecycle
    def path(self) -> Path:
        return self._path

    def open(self) -> bool:
        """Create the file and the tables if they are not there.

        Returns False rather than raising: a picture store that will not open
        is a library with no pictures, which is a state the whole feature is
        already built to render (every tile paints its wash).  It is never a
        reason for the app not to start.
        """
        if self._con is not None:
            return True
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(str(self._path), check_same_thread=False)
            con.row_factory = sqlite3.Row
            for statement in _SCHEMA:
                con.execute(statement)
            con.commit()
        except Exception:
            self._con = None
            return False
        self._con = con
        return True

    def close(self) -> None:
        if self._con is not None:
            try:
                self._con.close()
            finally:
                self._con = None

    def is_open(self) -> bool:
        return self._con is not None

    # ----------------------------------------------------------- the reading
    def record(self, media_id: str):
        """One title's picture record, or ``None``."""
        if self._con is None or not media_id:
            return None
        try:
            row = self._con.execute(
                "SELECT * FROM title_still WHERE media_id = ?",
                (str(media_id),)).fetchone()
        except Exception:
            return None
        return dict(row) if row is not None else None

    def records_for(self, media_ids) -> dict:
        """Every record among ``media_ids``, as ``{media_id: row}``.

        **The shape a page asks in, and the reason it is not a callable.**
        ``TileRow.set_watchlist`` already argued this: a question asked about
        one title when a band opens is a callable; a question asked about a
        hundred tiles on every rail build is one read and a dict.  Explore
        deals nine rows of twenty, so the callable form would be 180 queries
        per rebuild.

        Chunked at 900 because SQLite's default parameter ceiling is 999 and a
        library-wide call is a real caller (Manage Data counts with it).
        """
        ids = [str(i) for i in (media_ids or ()) if i]
        if self._con is None or not ids:
            return {}
        out = {}
        try:
            for start in range(0, len(ids), 900):
                chunk = ids[start:start + 900]
                marks = ",".join("?" * len(chunk))
                for row in self._con.execute(
                        "SELECT * FROM title_still WHERE media_id IN (%s)"
                        % marks, chunk):
                    out[row["media_id"]] = dict(row)
        except Exception:
            return out
        return out

    def counts(self) -> dict:
        """What the Manage Data band prints.

        A count and not a percentage: 4,447 is the number of titles the library
        holds *today*, and a bar that fills as the library shrinks would be
        lying in the one direction nobody expects.
        """
        blank = {"with_picture": 0, "chosen": 0, "discarded": 0, "no_frame": 0}
        if self._con is None:
            return blank
        try:
            blank["with_picture"] = self._con.execute(
                "SELECT COUNT(*) FROM title_still").fetchone()[0]
            blank["chosen"] = self._con.execute(
                "SELECT COUNT(*) FROM title_still WHERE still_origin <> ?",
                (ORIGIN_AUTO,)).fetchone()[0]
            blank["discarded"] = self._con.execute(
                "SELECT COUNT(*) FROM title_still_discard").fetchone()[0]
            blank["no_frame"] = self._con.execute(
                "SELECT COUNT(*) FROM title_still_attempt"
                " WHERE attempt_outcome = ?", (OUTCOME_NO_FRAME,)).fetchone()[0]
        except Exception:
            return blank
        return blank

    # ----------------------------------------------------------- the writing
    def set_picture(self, media_id: str, file_id: int, at_ms: int,
                    origin: str = ORIGIN_AUTO, *, focus_x: float = 0.5,
                    focus_y: float = 0.5, zoom: float = 1.0) -> bool:
        """Write a picture, **if this writer outranks the one already there.**

        Returns True when the row was written.  A False here is not a failure
        and must not be reported as one: it is the sweeper correctly declining
        to overwrite a frame a person chose, which happens thousands of times
        and is the feature working.
        """
        if self._con is None or not media_id:
            return False
        origin = str(origin or ORIGIN_AUTO)
        current = self.record(media_id)
        if current is not None and \
                origin_rank(current.get("still_origin")) > origin_rank(origin):
            return False
        try:
            self._con.execute(
                "INSERT INTO title_still (media_id, still_file_id,"
                " still_at_ms, still_focus_x, still_focus_y, still_zoom,"
                " still_origin) VALUES (?,?,?,?,?,?,?)"
                " ON CONFLICT(media_id) DO UPDATE SET"
                " still_file_id=excluded.still_file_id,"
                " still_at_ms=excluded.still_at_ms,"
                " still_focus_x=excluded.still_focus_x,"
                " still_focus_y=excluded.still_focus_y,"
                " still_zoom=excluded.still_zoom,"
                " still_origin=excluded.still_origin",
                (str(media_id), int(file_id), int(at_ms), float(focus_x),
                 float(focus_y), float(zoom), origin))
            self._con.commit()
        except Exception:
            return False
        return True

    def set_framing(self, media_id: str, focus_x: float, focus_y: float,
                    zoom: float) -> bool:
        """Re-aim an existing picture without changing which moment it is.

        Window 7's write.  It does **not** touch `still_origin`: repositioning
        the sweeper's guess does not make the moment your choice, and promoting
        it would quietly stop the sweeper ever improving that title.
        """
        if self._con is None or self.record(media_id) is None:
            return False
        try:
            self._con.execute(
                "UPDATE title_still SET still_focus_x=?, still_focus_y=?,"
                " still_zoom=? WHERE media_id=?",
                (float(focus_x), float(focus_y), float(zoom), str(media_id)))
            self._con.commit()
        except Exception:
            return False
        return True

    def clear_picture(self, media_id: str) -> bool:
        """*Revert to automatic* — drop the record, **keep the discards.**

        Forgetting the refusals here would hand the sweeper back every moment
        the household has already rejected, so the one button that means "you
        choose again" would offer the frames it was told not to.
        """
        if self._con is None or not media_id:
            return False
        try:
            self._con.execute("DELETE FROM title_still WHERE media_id = ?",
                              (str(media_id),))
            self._con.commit()
        except Exception:
            return False
        return True

    # ---------------------------------------------------------- the refusals
    def discard(self, media_id: str, file_id: int, at_ms: int) -> None:
        """Never offer this moment of this file as this title's picture."""
        if self._con is None or not media_id:
            return
        try:
            self._con.execute(
                "INSERT OR IGNORE INTO title_still_discard"
                " (media_id, discard_file_id, discard_at_ms) VALUES (?,?,?)",
                (str(media_id), int(file_id), int(at_ms)))
            self._con.commit()
        except Exception:
            return

    def discarded_seconds(self, media_id: str, file_id: int) -> tuple:
        """The refused moments, in **seconds**, ready for
        ``stills.draw_replacement_mark``'s ``used`` argument.

        Seconds and not milliseconds at the boundary because that is the unit
        every mark in `stills.py` is already in, and a units mismatch across a
        module edge is the class of bug §16 asks for units in names to prevent.
        """
        if self._con is None or not media_id:
            return ()
        try:
            rows = self._con.execute(
                "SELECT discard_at_ms FROM title_still_discard"
                " WHERE media_id = ? AND discard_file_id = ?",
                (str(media_id), int(file_id))).fetchall()
        except Exception:
            return ()
        return tuple(r[0] / 1000.0 for r in rows)

    # ------------------------------------------------------- the bookkeeping
    def note_attempt(self, media_id: str, file_id: int, signature: str,
                     outcome: str) -> None:
        """Record that the sweeper tried — **except when it could not.**

        ``OUTCOME_UNREACHABLE`` returns without writing, and that one line is
        what stops an unplugged drive from permanently marking seven thousand
        titles as tried.  Nothing about the title changed; only the moment did.
        """
        if self._con is None or not media_id or outcome == OUTCOME_UNREACHABLE:
            return
        try:
            self._con.execute(
                "INSERT INTO title_still_attempt (media_id, attempt_file_id,"
                " attempt_signature, attempt_count, attempt_outcome)"
                " VALUES (?,?,?,1,?)"
                " ON CONFLICT(media_id) DO UPDATE SET"
                " attempt_file_id=excluded.attempt_file_id,"
                " attempt_signature=excluded.attempt_signature,"
                " attempt_count=title_still_attempt.attempt_count + 1,"
                " attempt_outcome=excluded.attempt_outcome",
                (str(media_id), int(file_id), str(signature or ""),
                 str(outcome)))
            self._con.commit()
        except Exception:
            return

    def attempt(self, media_id: str):
        """What was recorded about trying this title, or ``None``.

        Public because ``OUTCOME_UNREACHABLE`` writing nothing is a rule that
        cannot be observed through `may_attempt` — that answers True both when
        nothing was recorded and when something harmless was — so a check
        written against it passes whether the rule holds or not.  A rule with
        no way to see it is a rule that will be deleted by somebody tidying up.
        """
        if self._con is None or not media_id:
            return None
        try:
            row = self._con.execute(
                "SELECT * FROM title_still_attempt WHERE media_id = ?",
                (str(media_id),)).fetchone()
        except Exception:
            return None
        return dict(row) if row is not None else None

    def may_attempt(self, media_id: str, file_id: int, signature: str) -> bool:
        """Is this title worth another ffmpeg run?

        No, only when the last attempt failed to find a frame **in the same cut
        of the same file**.  A different file (the format bubble moved) or a
        moved signature (the file was re-encoded) is a new question, and a
        previous success is not a refusal — it is re-derivable work.
        """
        if self._con is None or not media_id:
            return True
        try:
            row = self._con.execute(
                "SELECT * FROM title_still_attempt WHERE media_id = ?",
                (str(media_id),)).fetchone()
        except Exception:
            return True
        if row is None:
            return True
        if row["attempt_outcome"] != OUTCOME_NO_FRAME:
            return True
        return not (int(row["attempt_file_id"]) == int(file_id)
                    and str(row["attempt_signature"]) == str(signature or ""))
