"""The viewing log — one row per title per account, and nothing that can be rebuilt.

``LAYOUT.md`` §17.1 and §17.2.  This is build item 22: §17.4's page reads out
of here, and Explore's ``Logged`` flag has been waiting on it since §9.3 was
written, so nothing in §17 can be finished until it exists.

**One SQLite file, ``user_log.db``, beside ``profiles.json``.**  §10.3 chose
JSON for the profile and gave the reason — small, unrebuildable, hand-editable,
and never joined to anything.  Two of those three still hold here and the
fourth is why this file is different: ``profiles.json`` rewrites the **whole
file** with an ``fsync`` on every mutation, which is right for four Top 4 slots
and punishing for three thousand reviews of prose, where every field that
commits would rewrite megabytes.  The Log page also wants ``ORDER BY``,
``WHERE watch_count > 1`` and a count, which a JSON log re-derives in Python
every time the order changes.  **The accepted cost is real**: this is the one
user file that cannot be fixed in Notepad.

**``synchronous = FULL``, where ``local_data.db`` takes ``NORMAL``.**  A rescan
rebuilds that file; nothing rebuilds a review.  ``user_tag.db`` already pays
the same price for the same reason and cites this module for it — these are
the two files in the folder that earn it.

**No entry carries a date, and that is the design.**
``log_index`` — 1, 2, 3… per account, allocated once and **never reused** — is
the record of the order things were logged in, and it is the only one.  Asked
directly, the user settled it: *no published date, no record of one, an index
number starting at 1 instead*.  Everything downstream follows: "newest" means
the highest ``log_index``, an entry's only citable address is ``#1204``, and
the scrub spine's history lane in §17.7 is a picture of index position because
there is nothing else a chronology could be made of.

**Two side tables know about time, and neither touches an entry** (added on
request 2026-12-25).  ``log_change`` is the modified log: when the log was
changed and what kind of change it was, append-only, never shown.
``log_tally`` is the yearly count: a new entry or a raised ``watch_count`` adds
to the calendar year it happened in, holding the year and nothing finer.  They
are separate because they answer a removal differently — a deleted review stays
in the modified log and comes **off** the tally.  Both are written in the same
transaction as the edit they describe, so neither can drift from the entries.

**A stored counter, not ``MAX(log_index) + 1``.**  Delete the newest entry and
MAX+1 hands its number to the next one, so two different films will have been
**#40** over the file's life.  A gap in the numbering is a true record that
something was there; a reused number is a lie about the one ordering this file
keeps.  ``log_account.next_log_index`` is allocated the way
``next_account_number`` and ``next_root_number`` are, and takes the same guard:
a hand-edited file holding an index at or past the counter bumps it past.

**The whole log is read into memory on ``open()``**, exactly as ``UserTags``
reads every claim.  Three thousand entries is a couple of megabytes, the page
re-filters and re-sorts on every keystroke, and the alternative is a query per
repaint.  Writes go **disk, then memory, then the signal** — §10.4's rule: a
refused write must leave the app saying the old thing rather than the thing it
failed to record.

**No connection is held.**  ``_connect()`` is called and closed inside every
operation, which is ``UserTags``'s posture and ``Library``'s.  It is also what
makes the boot split safe without ``check_same_thread=False``: ``open()`` runs
on the boot thread and every write runs on the GUI thread, and the two never
share a ``sqlite3.Connection`` because no connection outlives its call.

**Built on the GUI thread and only ``open()``-ed on the boot thread**, for
§10.3's reason, and this is the fourth object in the app to need saying so: a
``QObject`` that takes the boot thread's affinity emits ``log_changed`` into a
thread that no longer exists, which looks exactly like a UI that ignores the
user.

**Every call takes ``account_id`` explicitly.**  ``UserProfile`` is the one
object that answers *which account is this app running on* (§3).  If this
object cached the live id as well, a swap would have to update both, and the
day the two disagree a review is written into the wrong person's log.  That is
also why the Log page listens to ``profile_changed`` as well as ``log_changed``
— a swap changes what it should be showing without the log changing at all.

**``account_id`` is here at all, unlike ``user_tag.db``.**  The sibling file
deliberately has none: *this film is adult* is a claim about the film, true for
the household or not at all.  A review is the opposite — it belongs to the
person who wrote it — so it is in the primary key, and the Log page is
per-account the whole way down.

**The manual entry.**  A film with no copy, no catalogue row and no ``tconst``
is still a film somebody watched, and ``Library`` is the app's only title
source (``app/catalogue.py`` is unwritten), so without this the film watched in
a cinema is unloggable.  A manual entry is a **whole entry** — it takes the
next index and holds a rating, an enjoyment, a count and writing like any other
— it simply names no title in the library, and the user types the title and the
year instead.  Three decisions hang off it:

* ``media_id`` is ``manual-<log_index>``.  It needs a key, the index is
  allocated in the same statement and is never reused, and every real id begins
  ``tt`` — so the synthetic one is readable by a human opening the database and
  can never collide with a real id.  **It is unique per account, not
  globally**: ``('001', 'manual-1')`` and ``('002', 'manual-1')`` both exist
  and are different entries.  Harmless inside this module, where every lookup
  is account-keyed first, and a trap for any consumer that keys by
  ``media_id`` alone — so do not.
* ``is_manual`` is **stored, not inferred from that prefix**.  Deriving a
  user-visible state from a string prefix is the ``ATTACH`` mistake §16.7
  spends a page on; the flag is the one source and the prefix is a courtesy.
* ``attach()`` is the counterpart, and it keeps everything except the identity:
  ``log_index``, the rating, the enjoyment, the count and every word survive,
  because the entry is the same entry — only what it *points at* changes.

**Films and TV shows are two logs, in two files** (2026-12-27).  ``user_log.db``
holds the films, ``tv_log.db`` the shows, and each has its own numbering, tally
and modified log because each is simply a ``UserLog`` of its own.  ``WatchLogs``
holds the pair.  No ``kind`` column: one table would have had one counter, and
renumbering a file nothing can rebuild was the alternative.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Signal

# The catalogue's copy, the one ``profile.py`` and ``user_tags.py`` both
# import — §10.3 records that there are two ``paths.py`` on purpose and that a
# user-data file should not add a third caller of the other one.
from .online_data.paths import data_dir

SCHEMA_VERSION = 1

#: Half-stars, 1–10.  **The float 0.5–5.0 exists nowhere in this program** —
#: one formatter turns halves into a painted string and nothing turns it back.
#: ``local_data/schema.py``'s units-in-the-name rule is why: ``runtime_min``
#: against ``duration_s`` is a silent scoring bug, and a rating stored in halves
#: and read as fives is the same bug with a friendlier face.
STAR_HALVES_MAX = 10

#: 1 down · 2 level · 3 up — the nod ``EntryEnjoymentSegment`` already draws
#: (§9.7).  0 means *not said*, which is a real value and not a missing one.
ENJOYMENT_MAX = 3

#: A logged title was watched.  To unlog it, delete the entry — a zero would
#: give "logged" two spellings and every reader two tests.
WATCH_COUNT_MIN = 1

#: The prefix a manual entry's synthetic id carries.  Readable, and it cannot
#: collide with an IMDb ``tt`` id.  **Not the source of ``is_manual``** — see
#: the module docstring.
MANUAL_PREFIX = "manual-"

#: ``media_kind``, the library column's own spelling → that log's file and the
#: prefix its manual entries carry.  The prefixes differ so that a manual id
#: names one entry across both files; both begin with ``MANUAL_PREFIX``.
LOG_FILES = {"movie": "user_log.db", "tv": "tv_log.db"}
_MANUAL_PREFIXES = {"movie": MANUAL_PREFIX, "tv": MANUAL_PREFIX + "tv-"}

#: Two edits this close together are one act.  Prose is saved 800 ms after every
#: pause, so without this one review would be fifty rows of ``log_change``; and
#: a − taken back with a + inside it restores the tally rather than counting a
#: watch that never happened.
SAME_EDIT_S = 10 * 60

#: The columns ``_set_field`` will write.  Derived from the dataclass rather
#: than typed twice, so a renamed field cannot leave a stale string behind.
_FIELDS = ("media_title", "log_text", "star_halves", "enjoyment_score",
           "watch_count", "manual_year")


def _text(value) -> str:
    """``None`` → ``""``, and never the string ``"None"``.

    One helper because three call sites had the same bug and one of them
    overwrote an irreplaceable title with it.
    """
    return "" if value is None else str(value)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS log_entry (
    account_id       TEXT    NOT NULL,          -- profiles.json's '001'
    media_id         TEXT    NOT NULL,          -- = matched_title.tconst,
                                                --   or 'manual-<log_index>'
    media_title      TEXT    NOT NULL DEFAULT '',
    log_index        INTEGER NOT NULL,          -- 1,2,3… per account, never reused
    log_text         TEXT    NOT NULL DEFAULT '',
    star_halves      INTEGER,                   -- 1–10; NULL = unrated
    enjoyment_score  INTEGER,                   -- 1–3;  NULL = not said
    watch_count      INTEGER NOT NULL DEFAULT 1,
    is_manual        INTEGER NOT NULL DEFAULT 0,
    manual_year      INTEGER,                   -- typed; NULL once attached
    PRIMARY KEY (account_id, media_id)
) WITHOUT ROWID;

-- The ordinal is unique per account and is the ledger's default order, so it
-- is an index rather than a constraint that happens to be useful.
CREATE UNIQUE INDEX IF NOT EXISTS log_entry_ordinal
    ON log_entry (account_id, log_index);
CREATE INDEX IF NOT EXISTS log_entry_rating
    ON log_entry (account_id, star_halves);
CREATE INDEX IF NOT EXISTS log_entry_watches
    ON log_entry (account_id, watch_count);

CREATE TABLE IF NOT EXISTS log_account (
    account_id      TEXT PRIMARY KEY,
    next_log_index  INTEGER NOT NULL DEFAULT 1
) WITHOUT ROWID;

-- The modified log.  Append-only: a deleted entry's history stays.
CREATE TABLE IF NOT EXISTS log_change (
    change_id    INTEGER PRIMARY KEY,
    changed_at   TEXT    NOT NULL,              -- local ISO time, with offset
    account_id   TEXT    NOT NULL,
    log_index    INTEGER NOT NULL,              -- survives an attach; media_id
                                                --   does not
    media_title  TEXT    NOT NULL DEFAULT '',
    what         TEXT    NOT NULL,              -- 'added', 'deleted',
                                                --   'attached', or a column
    old_value    TEXT,                          -- never the prose itself
    new_value    TEXT
);

-- Watches counted toward each calendar year, per entry, so removing an entry
-- can take back exactly what it added.
CREATE TABLE IF NOT EXISTS log_tally (
    account_id  TEXT    NOT NULL,
    log_index   INTEGER NOT NULL,
    year        INTEGER NOT NULL,
    watches     INTEGER NOT NULL,
    is_new      INTEGER NOT NULL DEFAULT 0,     -- 1 = first logged this year
    PRIMARY KEY (account_id, log_index, year)
) WITHOUT ROWID;

-- Totals from before the app counted, added to the tally when read.  The app
-- never writes this table; nothing can be taken back off it.  NULL = that
-- figure was never recorded, which the screen shows as a dash and not nought.
CREATE TABLE IF NOT EXISTS log_year_start (
    account_id   TEXT    NOT NULL,
    year         INTEGER NOT NULL,
    watches      INTEGER,
    new_entries  INTEGER,
    PRIMARY KEY (account_id, year)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS log_meta ( schema_version INTEGER NOT NULL );
"""


def user_log_db(create_parent: bool = False, kind: str = "movie") -> Path:
    """One kind's file.  Beside ``profiles.json`` and ``user_tag.db``.

    ``create_parent`` defaults to **False**, for the reason ``profiles_json``
    and ``user_tag_db`` both give: merely asking where a file *would* live must
    not mint ``%LOCALAPPDATA%\\Cinéma``.  ``open()`` makes the folder when it
    needs it.
    """
    return data_dir(create=create_parent) / LOG_FILES[kind]


# ================================================================== the entry

@dataclass(frozen=True)
class LogEntry:
    """One row.  Frozen, because every mutator here replaces rather than edits.

    That is not tidiness: the page holds references to these, so an in-place
    mutation would update a widget's copy of a value the write may then refuse
    — leaving the screen saying 4.5 while the file says nothing.  Replacing
    means the new object exists only after the write succeeded.  It is the
    lesson ``UserProfile.set_top_4_still`` learnt the hard way, applied to
    every field instead of one.

    **There is deliberately no rollback here**, unlike ``profile._commit``.
    That method snapshots the whole file because a JSON write replaces all of
    it; here a write is one UPDATE of one column, so "put it back" and "never
    put it forward" are the same thing, and the second needs no snapshot.

    ``media_title`` is a **snapshot and it is not redundant**.  This file
    outlives every rebuild of the library it describes — delete the copy,
    re-run Match, and the entry is still here — and an entry that cannot name
    its own subject is a lost review.  ``wash_index`` is deliberately *not*
    stored, for the opposite reason: ``Library.wash_index_for(media_id)``
    derives it from the id, so storing it would be a second copy of something
    that cannot drift.
    """

    account_id: str
    media_id: str
    log_index: int
    media_title: str = ""
    log_text: str = ""
    star_halves: int | None = None
    enjoyment_score: int | None = None
    watch_count: int = WATCH_COUNT_MIN
    is_manual: bool = False
    manual_year: int | None = None

    def is_rewatch(self) -> bool:
        """What the Rewatched filter asks, in one place rather than six."""
        return self.watch_count >= 2

    def stars_text(self) -> str:
        """``4.5``, or an em dash.  **The only place halves become a decimal.**

        Named for what it returns rather than ``stars()``, because a caller who
        wanted the number would then have a float that means the same thing as
        ``star_halves`` and disagrees with it about scale.
        """
        if not self.star_halves:
            return "—"
        return "%g" % (self.star_halves / 2.0)


def _entry_from_row(row) -> LogEntry:
    """One row → one ``LogEntry``.  Raises, and ``_read`` drops what it raises on.

    Deliberately strict rather than forgiving: a cell this cannot read is a
    cell nobody understands, and inventing a value for it would put a number
    on screen that the file does not hold.
    """
    stars = row["star_halves"]
    enjoy = row["enjoyment_score"]
    year = row["manual_year"]
    return LogEntry(
        account_id=str(row["account_id"]),
        media_id=str(row["media_id"]),
        log_index=int(row["log_index"]),
        media_title=str(row["media_title"] or ""),
        log_text=str(row["log_text"] or ""),
        star_halves=int(stars) if stars else None,
        enjoyment_score=int(enjoy) if enjoy else None,
        watch_count=max(WATCH_COUNT_MIN, int(row["watch_count"] or 1)),
        is_manual=bool(row["is_manual"]),
        manual_year=int(year) if year is not None else None,
    )


@dataclass(frozen=True)
class YearTotal:
    """One calendar year of the tally.  ``watches`` includes the new entries;
    ``None`` is a figure from before the app counted that nobody recorded."""

    year: int
    watches: int | None
    new_entries: int | None


# =================================================================== the log

class UserLog(QObject):
    """Every account's entries, and one signal.

    Reloadable **in place** rather than replaced, which is ``UserProfile``'s
    load-bearing decision applied here: a binding made once at construction
    stays valid for the life of the app, so a swap re-wires nothing.
    """

    #: Something in the log changed — a rating, a word, a new entry, an attach.
    #: **One signal and not one per field**, for §10.4's reason: the Log page
    #: re-reads whatever it displays, and a per-field set would be five
    #: connections every listener needs anyway.  Carries nothing, because every
    #: listener re-reads from the account it is showing rather than from the
    #: argument.
    log_changed = Signal()

    def __init__(self, path=None, parent=None, kind: str = "movie"):
        super().__init__(parent)
        #: ``movie`` or ``tv`` — which of the two logs this is.
        self.kind = kind
        # A **file** path, like ``UserTags``, and not a directory like
        # ``Library``.  The nearest sibling wins: ``Library``'s seam is a
        # folder because it opens two files inside one; this opens exactly one,
        # and without the seam the first thing ``smoke_test.py`` would do is
        # write into the log of whoever ran it.
        self._path = Path(path).expanduser() if path is not None else None
        self._available = False
        self._error = ""
        #: ``account_id`` → ``media_id`` → ``LogEntry``.  The whole file, in
        #: memory, for the reason the module docstring gives.
        self._entries: dict = {}
        #: ``account_id`` → the next ordinal this account will hand out.
        self._next: dict = {}
        #: ``account_id`` → ``YearTotal``s, newest year first.
        self._years: dict = {}
        #: ``(account_id, log_index)`` → when a lowered count last took watches
        #: off the tally, and the years they came from (0 = never counted).
        self._taken_back: dict = {}
        #: The clock, as a seam: a test has to be able to cross New Year.
        self._now = datetime.now

    # ------------------------------------------------------------------ paths
    def db_path(self) -> Path:
        """Resolved late, and without creating anything."""
        if self._path is None:
            self._path = user_log_db(create_parent=False, kind=self.kind)
        return self._path

    def _connect(self):
        con = sqlite3.connect(self.db_path(), isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode = WAL")
        # FULL and not NORMAL: ``local_data.db`` is rebuildable and this is
        # not.  See the module docstring.
        con.execute("PRAGMA synchronous = FULL")
        return con

    # ------------------------------------------------------------------- open
    def open(self) -> None:
        """Create the file if it is not there, then read all of it in.

        Creating on open is right here and would be wrong for the library:
        this file has no other author.  Nothing else writes it, nothing
        rebuilds it, and an empty one is the correct state of a fresh install
        rather than a failure to report — which is exactly why an *unreadable*
        one must not be mistaken for it, and why every failure below lands in
        ``_available = False`` with every reader answering empty.
        """
        self._error = ""
        self._entries = {}
        self._next = {}
        self._years = {}
        self._taken_back = {}
        try:
            path = self.db_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            con = self._connect()
            try:
                con.executescript(_SCHEMA)
                row = con.execute(
                    "SELECT schema_version FROM log_meta").fetchone()
                if row is None:
                    con.execute(
                        "INSERT INTO log_meta (schema_version) VALUES (?)",
                        (SCHEMA_VERSION,))
                elif int(row["schema_version"]) > SCHEMA_VERSION:
                    # ``CREATE TABLE IF NOT EXISTS`` accepts a table of a
                    # different shape without a word, so a file from a newer
                    # build opens as v1 and then dies somewhere in the parser
                    # with a message naming nothing useful.  Refusing here is
                    # the only place the version stamp earns its keep — it was
                    # written and never read until a review pointed that out.
                    raise ValueError(
                        "user_log.db is version %d; this build understands %d"
                        % (int(row["schema_version"]), SCHEMA_VERSION))
                self._read(con)
            finally:
                con.close()
            self._available = True
        except Exception as exc:                       # pragma: no cover
            # The same posture as ``Library.open`` and ``UserTags.open``: the
            # file is on somebody's disk and the ways a disk can fail are not
            # knowable from here.  An unavailable log must not stop the app
            # opening.
            self._available = False
            self._error = str(exc)
        # Outside the try, so listeners are told even when it failed.
        self.log_changed.emit()

    def _read(self, con) -> None:
        """Build locals, assign last.

        ``UserTags._read`` does the same and it is not a style: filling
        ``self._entries`` row by row means an exception partway leaves the
        successfully-parsed prefix on screen with nothing saying so, and two of
        six reviews looks exactly like having lost four.  Assigning at the end
        makes a failed read produce *nothing*, which the empty-log path already
        handles honestly.

        **A row that cannot be parsed costs one row, not the file** — and that
        is safe here in a way it is not for ``profiles.json``: nothing ever
        rewrites this file whole, so a dropped row stays on disk untouched and
        comes back the day the reader understands it.  ``profile._apply`` makes
        the same trade for one account.
        """
        entries: dict = {}
        dropped = 0
        for row in con.execute("SELECT * FROM log_entry"):
            try:
                entry = _entry_from_row(row)
            except Exception:
                dropped += 1
                continue
            entries.setdefault(entry.account_id, {})[entry.media_id] = entry
        nxt: dict = {}
        for row in con.execute("SELECT * FROM log_account"):
            try:
                nxt[str(row["account_id"])] = max(
                    1, int(row["next_log_index"] or 1))
            except Exception:
                continue
        # A hand-edited file that inserted an entry without bumping the counter
        # must not be able to hand out an ordinal that is already in use — the
        # guard ``config.py`` puts on ``next_root_number`` and ``profile.py``
        # on ``next_account_number``, and here it protects the one promise this
        # file makes.
        for account_id, rows in entries.items():
            highest = max((e.log_index for e in rows.values()), default=0)
            if nxt.get(account_id, 1) <= highest:
                nxt[account_id] = highest + 1
        years = self._read_years(con)
        self._entries = entries
        self._next = nxt
        self._years = years
        if dropped:
            # Recorded rather than silent, even though §2 has nowhere to show
            # it yet.  A number here is the difference between "the file is
            # fine" and "the file is fine except for four rows".
            self._error = "%d log row%s could not be read and were left alone" % (
                dropped, "" if dropped == 1 else "s")

    def is_available(self) -> bool:
        return self._available

    def error(self) -> str:
        """Why the log could not be opened, or ``""`` for "there is nothing wrong".

        Nothing on screen says so yet.  §2 has **no error role**, which is now
        recorded against four features — the Manage Data readout, an unreadable
        profile, an unreadable tag file, and this.
        """
        return self._error

    # --------------------------------------------------------------- accounts
    def ensure_account(self, account_id: str) -> bool:
        """Give an account a counter row.  Idempotent, and safe to over-call.

        Called by boot for every account the profile already holds, and by the
        Swap Account screen when it makes one — but ``_take_index`` ensures it
        too, so the one path that matters cannot be forgotten.  That belt and
        braces is deliberate: a rule somebody has to remember is a rule that
        gets missed, and the cost of calling this twice is one no-op INSERT.
        """
        account_id = str(account_id)
        if not account_id or not self._available:
            return False
        if account_id in self._next:
            return True
        # Read the counter **back** rather than stamping 1.  ``INSERT OR
        # IGNORE`` is a no-op when the row is already there — which is exactly
        # the second-instance case §3 says has no guard — and stamping 1 over
        # it makes the create band advertise ``#1`` for an account whose next
        # ordinal is 6.  ``#1204`` is called an entry's only citable address a
        # few lines up; advertising the wrong one is not a display bug.
        try:
            con = self._connect()
            try:
                con.execute("INSERT OR IGNORE INTO log_account "
                            "(account_id, next_log_index) VALUES (?, 1)",
                            (account_id,))
                row = con.execute("SELECT next_log_index FROM log_account "
                                  "WHERE account_id = ?",
                                  (account_id,)).fetchone()
            finally:
                con.close()
        except Exception as exc:                       # pragma: no cover
            self._error = str(exc)
            return False
        self._next[account_id] = max(1, int(row["next_log_index"]) if row else 1)
        return True

    def next_log_index(self, account_id: str) -> int:
        """The ordinal the next entry will take.  What the create band prints.

        It prints it in ``TEXT_TERTIARY`` precisely because this is a number
        the entry does **not** have yet — nothing is allocated until the first
        mark or the first character (§17.6).
        """
        return int(self._next.get(str(account_id), 1))

    # ---------------------------------------------------------------- reading
    def _rows(self, account_id: str) -> dict:
        return self._entries.get(str(account_id), {})

    def entry(self, account_id: str, media_id: str):
        """One entry, or ``None``.  The editor's whole read."""
        return self._rows(account_id).get(str(media_id))

    def is_logged(self, account_id: str, media_id: str) -> bool:
        """What §9.7's ``Logged`` control draws itself from."""
        return str(media_id) in self._rows(account_id)

    def entries(self, account_id: str) -> tuple:
        """Every entry for one account, newest logged first.

        All of them, with no ``limit`` and no ``order`` argument, and that is
        the design rather than an omission.  The ledger sorts by title, year,
        rating and watches as well as by ordinal, and three of those are
        **library** facts this file has never heard of — so the one place that
        can sort them is the page, after the join, in Python (§17.9).  Handing
        out an ``ORDER BY`` here would be offering half an answer.
        """
        rows = self._rows(account_id)
        return tuple(sorted(rows.values(), key=lambda e: -e.log_index))

    def entry_count(self, account_id: str) -> int:
        return len(self._rows(account_id))

    def rewatch_count(self, account_id: str) -> int:
        """Entries watched two or more times — the header's second numeral."""
        return sum(1 for e in self._rows(account_id).values() if e.is_rewatch())

    def logged_library_ids(self, account_id: str) -> frozenset:
        """The ids Explore's ``Hide → Logged`` subtracts — *the logged entries
        that name a library title*.

        **Manual entries are excluded, and that is not a detail.**  They name
        no library title, so a ``manual-1482`` in a set of ``tconst``s is a key
        nothing matches — it would sit there for ever, silently, hiding
        nothing and looking like it worked.

        **It was ``logged_media_ids`` until 2026-08-24, and the rename is the
        whole of Decision 1** (§19.1).  The exclusion above is right and the
        name was not: with it, a manual entry was *logged* and not ``Logged``
        — one word with two meanings, which is the exact defect §17.1 refuses a
        zero ``watch_count`` to avoid.  It was invisible only while nothing
        read either.  ``is_logged`` stays truthful **per title**, manual
        entries included, and is what the band's mark and the popup's state
        both draw themselves from; this one answers the narrower question the
        Explore filter actually asks.  Two questions, two names — §16's whole
        job.
        """
        return frozenset(e.media_id
                         for e in self._rows(account_id).values()
                         if not e.is_manual)

    def rated_library_ids(self, account_id: str) -> tuple:
        """The library titles this account has **rated**, best first — §9.13's
        row 9, *Your highest rated*.

        **A tuple and not a frozenset, because the order IS the answer.**
        Every other id list this class hands out is a membership question;
        this one is a ranking, and the rail that receives it draws the tiles in
        exactly this sequence.

        Ordered ``star_halves`` descending, then ``log_index`` descending.
        **The second key is forced rather than chosen:** §17.1 puts no date
        anywhere in this file, so the order things were logged in is the only
        chronology it owns, and "most recently logged" is the only tiebreak
        available to the many films that will sit together on five stars.
        Ranking the ties by ``imdb_rating`` was the alternative and it is the
        wrong one — it would quietly put IMDb back inside the one rail that
        just stopped being IMDb's.

        **Unrated entries are excluded, not sorted last.** ``star_halves`` is
        NULL for an entry with a watch count and no stars, and a film you
        logged without rating is not a film you rated highly.

        Manual entries are excluded for ``logged_library_ids``' reason: they
        name no library title, so no rail could hydrate them.

        Read off the rows already in memory rather than through
        ``log_entry_rating``.  The index is there and would serve, but this
        class keeps every entry loaded and a second read of the same facts is
        a second thing that can disagree with the first.
        """
        rows = [e for e in self._rows(account_id).values()
                if not e.is_manual and e.star_halves]
        rows.sort(key=lambda e: (-int(e.star_halves), -int(e.log_index)))
        return tuple(e.media_id for e in rows)

    def current_year(self) -> int:
        return self._now().year

    def year_totals(self, account_id: str) -> tuple:
        """The yearly tally, newest year first, and always this year.

        This year is there at nought from the first of January, before
        anything has been logged in it.
        """
        totals = self._years.get(str(account_id), ())
        this_year = self.current_year()
        if not any(t.year == this_year for t in totals):
            totals = tuple(sorted((*totals, YearTotal(this_year, 0, 0)),
                                  key=lambda t: -t.year))
        return totals

    # -------------------------------------------- the modified log, the tally
    #
    # Every method here takes the caller's connection and runs inside its
    # transaction: the edit, its record and its count land together or not at
    # all.

    @staticmethod
    def _read_years(con) -> dict:
        out: dict = {}
        for row in con.execute(
                "SELECT account_id, year, SUM(watches) AS watches,"
                " SUM(new_entries) AS new_entries FROM ("
                "  SELECT account_id, year, watches, is_new AS new_entries"
                "  FROM log_tally UNION ALL"
                "  SELECT account_id, year, watches, new_entries"
                "  FROM log_year_start)"
                " GROUP BY account_id, year ORDER BY year DESC"):
            out.setdefault(str(row["account_id"]), []).append(YearTotal(
                int(row["year"]), row["watches"], row["new_entries"]))
        return {account: tuple(totals) for account, totals in out.items()}

    def _record_change(self, con, entry: LogEntry, what: str,
                       old=None, new=None) -> None:
        now = self._now().astimezone()
        stamp = now.isoformat(timespec="seconds")
        if what == "log_text":
            # The prose is already in the entry; a copy per save would outgrow
            # the log.  Only that the writing changed is recorded.
            old = new = None
            last = con.execute(
                "SELECT * FROM log_change ORDER BY change_id DESC LIMIT 1"
            ).fetchone()
            if (last is not None and last["what"] == what
                    and last["account_id"] == entry.account_id
                    and last["log_index"] == entry.log_index
                    and 0 <= (now - datetime.fromisoformat(last["changed_at"])
                              ).total_seconds() < SAME_EDIT_S):
                con.execute("UPDATE log_change SET changed_at = ? "
                            "WHERE change_id = ?", (stamp, last["change_id"]))
                return
        con.execute(
            "INSERT INTO log_change (changed_at, account_id, log_index,"
            " media_title, what, old_value, new_value)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (stamp, entry.account_id, entry.log_index, entry.media_title, what,
             None if old is None else str(old),
             None if new is None else str(new)))

    def _tally_add(self, con, entry: LogEntry, watches: int,
                   is_new: bool = False) -> None:
        """Count ``watches`` toward this year — or, straight after a −, back
        toward wherever that − took them from."""
        when, years = self._taken_back.pop(
            (entry.account_id, entry.log_index), (0.0, []))
        if time.monotonic() - when >= SAME_EDIT_S:
            years = []
        this_year = self.current_year()
        for _ in range(watches):
            year = years.pop() if years else this_year
            if not year:
                continue
            con.execute(
                "INSERT INTO log_tally (account_id, log_index, year, watches,"
                " is_new) VALUES (?, ?, ?, 1, ?)"
                " ON CONFLICT (account_id, log_index, year)"
                " DO UPDATE SET watches = watches + 1",
                (entry.account_id, entry.log_index, year, int(is_new)))
        if years:
            self._taken_back[(entry.account_id, entry.log_index)] = (
                when, years)

    def _tally_take_back(self, con, entry: LogEntry, watches: int) -> None:
        """A lowered count comes off the newest year that counted it.

        A watch from before the tally existed is in no year, so there is
        nothing to take off for it — remembered as year 0 so that putting it
        straight back does not count it either.
        """
        key = (entry.account_id, entry.log_index)
        when, years = self._taken_back.get(key, (0.0, []))
        if time.monotonic() - when >= SAME_EDIT_S:
            years = []
        years = list(years)
        for _ in range(watches):
            row = con.execute(
                "SELECT MAX(year) FROM log_tally "
                "WHERE account_id = ? AND log_index = ? AND watches > 0",
                key).fetchone()
            year = int(row[0] or 0)
            if year:
                con.execute(
                    "UPDATE log_tally SET watches = watches - 1 "
                    "WHERE account_id = ? AND log_index = ? AND year = ?",
                    (*key, year))
            years.append(year)
        self._taken_back[key] = (time.monotonic(), years)

    def _note_field(self, con, entry: LogEntry, column: str, value) -> None:
        self._record_change(con, entry, column, getattr(entry, column), value)
        if column == "watch_count":
            delta = value - entry.watch_count
            if delta > 0:
                self._tally_add(con, entry, delta)
            else:
                self._tally_take_back(con, entry, -delta)

    def _note_delete(self, con, entry: LogEntry) -> None:
        """The record of the deletion is kept; what the entry counted is not."""
        self._record_change(con, entry, "deleted")
        con.execute("DELETE FROM log_tally "
                    "WHERE account_id = ? AND log_index = ?",
                    (entry.account_id, entry.log_index))

    # ---------------------------------------------------------------- writing
    def _exec(self, sql: str, args=(), require_row: bool = False,
              also=None) -> bool:
        """One edit, one transaction, and memory untouched on failure.

        ``also(con)`` runs after the statement and before the commit — the
        change's own record and its place in the yearly tally.

        §10.4's rule needs the write to have happened before anything
        repaints, so a refused write must leave the app saying the old thing
        rather than the thing it failed to record.

        **``require_row`` exists because a zero-row UPDATE does not raise.**
        Without it every ``UPDATE … WHERE media_id = ?`` reports success
        against a row another instance deleted while this one was open, and
        the user rates a film, writes eight hundred words, watches each save
        confirm, and loses all of it at the next start — the precise failure
        this method's own docstring claims is impossible.  Found by review,
        not by the tests.
        """
        if not self._available:
            return False
        try:
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                cur = con.execute(sql, args)
                if require_row and cur.rowcount == 0:
                    # Closing the connection rolls the transaction back.
                    self._error = "the row this edit belongs to is gone"
                    return False
                if also is not None:
                    also(con)
                years = self._read_years(con)
                con.execute("COMMIT")
            finally:
                con.close()
            self._years = years
            return True
        except Exception as exc:                       # pragma: no cover
            self._error = str(exc)
            return False

    def _set_field(self, account_id: str, media_id: str, column: str,
                   value, **replace_kw) -> bool:
        """Disk, then memory, then the signal — in that order, every time.

        ``column`` is never user input: every caller below passes a literal, so
        the interpolation is closed even though the value is bound.  Written as
        one helper because six mutators with the same three-step body is six
        chances to get the order wrong once.
        """
        # The interpolation is closed today — every caller below passes a
        # literal — but the column and the ``replace()`` keyword arrive as two
        # independent arguments with nothing checking they agree.  Making them
        # disagree writes one field to disk and a different one to memory:
        # right all session, wrong after a restart.  Asserting closes both that
        # hazard and any future route into the interpolation.
        assert column in _FIELDS, column
        assert set(replace_kw) == {column}, (column, sorted(replace_kw))
        entry = self.entry(account_id, media_id)
        if entry is None or not self._available:
            return False
        if not self._exec(
                "UPDATE log_entry SET %s = ? "
                "WHERE account_id = ? AND media_id = ?" % column,
                (value, entry.account_id, entry.media_id), require_row=True,
                also=lambda con: self._note_field(con, entry, column, value)):
            return False
        self._entries[entry.account_id][entry.media_id] = replace(
            entry, **replace_kw)
        self.log_changed.emit()
        return True

    def _take_index(self, con, account_id: str) -> int:
        """Allocate an ordinal inside the caller's transaction.

        Reads the counter from the **file** rather than from ``self._next``,
        because the two could differ if another instance wrote between them —
        there is still no single-instance guard (§3), and this is the one
        number in the program where a duplicate is unrecoverable.
        """
        con.execute("INSERT OR IGNORE INTO log_account "
                    "(account_id, next_log_index) VALUES (?, 1)",
                    (account_id,))
        row = con.execute("SELECT next_log_index FROM log_account "
                          "WHERE account_id = ?", (account_id,)).fetchone()
        # **The allocator is the guard, and ``_read``'s copy of it is only for
        # display.**  A first version consulted the counter alone; an
        # adversarial review then showed that losing the ``log_account`` row —
        # a DELETE, a DB-browser table recreate, an older backup of that one
        # table — hands out an ordinal already in use, and every future write
        # for that account fails on the unique index for ever.  ``MAX`` costs
        # one lookup on ``log_entry_ordinal`` and closes the hand-edit case,
        # the deleted-counter case, and any future loss of that index.
        used = con.execute("SELECT MAX(log_index) FROM log_entry "
                           "WHERE account_id = ?", (account_id,)).fetchone()[0]
        index = max(1, int(row["next_log_index"] if row else 1),
                    int(used or 0) + 1)
        con.execute("UPDATE log_account SET next_log_index = ? "
                    "WHERE account_id = ?", (index + 1, account_id))
        return index

    def _insert(self, account_id: str, media_id, media_title: str,
                manual: bool, manual_year, star_halves, enjoyment_score,
                log_text: str, watch_count: int):
        """The one place a row is created.  Returns the ``LogEntry`` or ``None``.

        Index allocation and the insert are **one transaction**, so a failure
        cannot leave the counter ahead of the rows it counts — which would burn
        an ordinal permanently, in the only ordering this file has.
        """
        account_id = str(account_id)
        if not account_id or not self._available:
            return None
        try:
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                index = self._take_index(con, account_id)
                key = (_MANUAL_PREFIXES[self.kind] + str(index) if manual
                       else str(media_id))
                con.execute(
                    "INSERT INTO log_entry (account_id, media_id, media_title,"
                    " log_index, log_text, star_halves, enjoyment_score,"
                    " watch_count, is_manual, manual_year)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (account_id, key, media_title, index, log_text,
                     star_halves, enjoyment_score, watch_count,
                     1 if manual else 0, manual_year))
                entry = LogEntry(account_id=account_id, media_id=key, log_index=index,
                                 media_title=media_title, log_text=log_text,
                                 star_halves=star_halves,
                                 enjoyment_score=enjoyment_score,
                                 watch_count=watch_count, is_manual=manual,
                                 manual_year=manual_year)
                self._record_change(con, entry, "added", new=watch_count)
                self._tally_add(con, entry, watch_count, is_new=True)
                years = self._read_years(con)
                con.execute("COMMIT")
            finally:
                con.close()
        except Exception as exc:                       # pragma: no cover
            self._error = str(exc)
            return None
        self._years = years
        self._entries.setdefault(account_id, {})[key] = entry
        self._next[account_id] = index + 1
        self.log_changed.emit()
        return entry

    def add_entry(self, account_id: str, media_id: str, media_title: str = "",
                  star_halves=None, enjoyment_score=None, log_text: str = "",
                  watch_count: int = WATCH_COUNT_MIN):
        """Log a library title.  ``None`` if refused.

        **Refuses a title that already has an entry** rather than raising an
        ``IntegrityError`` afterwards, because the picker is where the user can
        still do something about it (§17.6).

        ``None`` here means one of four things — already logged, no id, the log
        is unavailable, or the write failed — and the caller is expected to
        have asked ``entry()`` first, which is what makes "choosing an
        already-logged title reopens the first one" true at the call site
        rather than here.  ``error()`` distinguishes the last two.
        """
        media_id = str(media_id)
        if not media_id or self.is_logged(account_id, media_id):
            return None
        return self._insert(account_id, media_id, _text(media_title), False, None,
                            _clean_stars(star_halves),
                            _clean_enjoyment(enjoyment_score), _text(log_text),
                            _clean_watches(watch_count))

    def add_manual_entry(self, account_id: str, media_title: str,
                         manual_year=None, star_halves=None,
                         enjoyment_score=None, log_text: str = "",
                         watch_count: int = WATCH_COUNT_MIN):
        """Log something the library has never heard of.  ``None`` if refused.

        The title is the only required field: a manual entry with no year is
        ordinary — a year nobody typed is better absent than guessed.
        """
        media_title = _text(media_title).strip()
        if not media_title:
            return None
        return self._insert(account_id, None, media_title, True,
                            _clean_year(manual_year), _clean_stars(star_halves),
                            _clean_enjoyment(enjoyment_score), _text(log_text),
                            _clean_watches(watch_count))

    # ---------------------------------------------------------- the mutators
    def set_star_halves(self, account_id: str, media_id: str,
                        half_steps) -> bool:
        """1–10, or 0/``None`` to unrate.

        Zero **clears** rather than storing a zero, for the reason
        ``set_resume`` gives about position: "unrated" and "rated nothing" are
        the same fact, and keeping both spellings would mean every reader tests
        for two.  It also matches ``EntryRating``, which emits 0 for unrated.
        """
        value = _clean_stars(half_steps)
        entry = self.entry(account_id, media_id)
        if entry is None or entry.star_halves == value:
            return False
        return self._set_field(account_id, media_id, "star_halves", value,
                               star_halves=value)

    def set_enjoyment_score(self, account_id: str, media_id: str,
                            score) -> bool:
        """1–3, or 0/``None`` for *not said*."""
        value = _clean_enjoyment(score)
        entry = self.entry(account_id, media_id)
        if entry is None or entry.enjoyment_score == value:
            return False
        return self._set_field(account_id, media_id, "enjoyment_score", value,
                               enjoyment_score=value)

    def set_log_text(self, account_id: str, media_id: str, text: str) -> bool:
        """The writing.  Committed on blur, on Escape, and 800 ms after the
        last keystroke — never on every character (§17.6)."""
        text = "" if text is None else str(text)
        entry = self.entry(account_id, media_id)
        if entry is None or entry.log_text == text:
            return False
        return self._set_field(account_id, media_id, "log_text", text,
                               log_text=text)

    def set_watch_count(self, account_id: str, media_id: str, count) -> bool:
        """Floored at 1, at the door rather than at the write, so a refusal
        names the caller and not the disk."""
        value = _clean_watches(count)
        entry = self.entry(account_id, media_id)
        if entry is None or entry.watch_count == value:
            return False
        return self._set_field(account_id, media_id, "watch_count", value,
                               watch_count=value)

    def bump_watch_count(self, account_id: str, media_id: str,
                         by: int = 1) -> bool:
        """What the − and + diamonds call.

        **Playback never calls this**, and that is a decision rather than a
        gap: with no dates in the file a wrong increment cannot be located
        afterwards — the user would know the number is off by one and not which
        title.  A count you typed is a count you can trust.
        """
        entry = self.entry(account_id, media_id)
        if entry is None:
            return False
        try:
            step = int(by)
        except (TypeError, ValueError, OverflowError):
            # Every other mutator answers False for junk; this one used to
            # raise ``TypeError`` straight into a diamond's click handler.
            return False
        return self.set_watch_count(account_id, media_id,
                                    entry.watch_count + step)

    def set_media_title(self, account_id: str, media_id: str,
                        media_title: str) -> bool:
        """Rename a manual entry's subject, or re-snapshot an attached one."""
        # ``str(None)`` is ``"None"`` and it is truthy, so it sails past the
        # guard below and overwrites the one field that makes an entry
        # nameable.  The natural caller is a re-snapshot after a library
        # rebuild, where ``None`` means "the library no longer holds it" — the
        # exact case where destroying the snapshot is worst.  ``set_log_text``
        # already got this right; this did not, until a review said so.
        media_title = "" if media_title is None else str(media_title).strip()
        entry = self.entry(account_id, media_id)
        if entry is None or not media_title or entry.media_title == media_title:
            return False
        return self._set_field(account_id, media_id, "media_title",
                               media_title, media_title=media_title)

    def set_manual_year(self, account_id: str, media_id: str, year) -> bool:
        """The typed year.  Refused on an attached entry, where year is a
        library fact and a second copy of it could only drift."""
        entry = self.entry(account_id, media_id)
        if entry is None or not entry.is_manual:
            return False
        value = _clean_year(year)
        if entry.manual_year == value:
            return False
        return self._set_field(account_id, media_id, "manual_year", value,
                               manual_year=value)

    # ----------------------------------------------------------------- attach
    def attach(self, account_id: str, manual_media_id: str,
               media_id: str, media_title: str = "") -> bool:
        """Give a manual entry a real title.  One ``UPDATE``, everything kept.

        ``log_index``, the rating, the enjoyment, the watch count and every
        word survive: it is the same entry, and only what it points at changes.
        That is the whole reason attach exists rather than "delete and re-add",
        which would burn the original ordinal and lose the entry's place in the
        one chronology this file has.

        **Refuses a target that already has an entry**, and that is structural
        rather than tidy: the primary key is ``(account_id, media_id)``, so
        attaching to a logged title would ask one row to be two.  §17.6 puts
        the same rule in the picker, which is where the user can still choose
        differently; this is the floor under it.  Merging the two entries is
        not offered — it would mean choosing which rating, which count and
        which words survive, and that is a question, not a button (§13).
        """
        entry = self.entry(account_id, manual_media_id)
        media_id = str(media_id)
        if (entry is None or not entry.is_manual or not media_id
                or not self._available):
            return False
        if media_id.startswith(MANUAL_PREFIX):
            return False
        if self.is_logged(account_id, media_id):
            return False
        title = ("" if media_title is None
                 else str(media_title).strip()) or entry.media_title
        if not self._exec(
                "UPDATE log_entry SET media_id = ?, media_title = ?, "
                "is_manual = 0, manual_year = NULL "
                "WHERE account_id = ? AND media_id = ?",
                (media_id, title, entry.account_id, entry.media_id),
                require_row=True,
                also=lambda con: self._record_change(
                    con, entry, "attached", entry.media_id, media_id)):
            return False
        rows = self._entries[entry.account_id]
        rows.pop(entry.media_id, None)
        rows[media_id] = replace(entry, media_id=media_id, media_title=title,
                                 is_manual=False, manual_year=None)
        self.log_changed.emit()
        return True

    # ----------------------------------------------------------------- delete
    def delete_entry(self, account_id: str, media_id: str) -> bool:
        """Remove an entry.  **The ordinal is not freed.**

        The sequence keeps its hole, and the hole is real history: something
        was there, and a file whose only chronology is an ordinal cannot afford
        to have that ordinal mean two different things.  The counter is never
        wound back.

        Destructive, against the second file in the folder that nothing can
        rebuild — so §17.6 routes the press through §11.6's confirm panel.
        This method is the floor and does not confirm anything itself.
        """
        entry = self.entry(account_id, media_id)
        if entry is None or not self._available:
            return False
        if not self._exec("DELETE FROM log_entry "
                          "WHERE account_id = ? AND media_id = ?",
                          (entry.account_id, entry.media_id),
                          require_row=True,
                          also=lambda con: self._note_delete(con, entry)):
            return False
        self._entries[entry.account_id].pop(entry.media_id, None)
        self.log_changed.emit()
        return True


# ================================================================= the pair

class WatchLogs(QObject):
    """The film log and the TV log, and the questions that need both.

    Anything that writes, counts or numbers entries takes **one** log, from
    ``for_kind`` or ``for_title``.  What is answered here across the pair is
    only ever about one title — *has this been logged* — where the answer is
    the same whichever file holds it.
    """

    #: Either log changed.
    log_changed = Signal()

    def __init__(self, films_path=None, tv_path=None, parent=None):
        super().__init__(parent)
        if tv_path is None and films_path is not None:
            # A test that sandboxes one file must not open the real other one.
            tv_path = Path(films_path).with_name(LOG_FILES["tv"])
        self.films = UserLog(films_path, self, kind="movie")
        self.tv = UserLog(tv_path, self, kind="tv")
        for log in (self.films, self.tv):
            log.log_changed.connect(self.log_changed)

    def open(self) -> None:
        self.films.open()
        self.tv.open()

    def ensure_account(self, account_id: str) -> bool:
        films = self.films.ensure_account(account_id)
        return self.tv.ensure_account(account_id) and films

    def for_kind(self, media_kind: str) -> UserLog:
        return self.tv if media_kind == "tv" else self.films

    def for_title(self, account_id: str, media_id: str,
                  media_kind: str = "") -> UserLog:
        """The log a title's entry is in or, with no entry, belongs in.

        ``media_kind`` is ``Library.log_kind``'s answer, not the raw column.
        The entry wins over it: a title already logged on one side stays there
        rather than being offered a second entry.
        """
        for log in (self.films, self.tv):
            if log.is_logged(account_id, media_id):
                return log
        return self.for_kind(media_kind)

    def entry(self, account_id: str, media_id: str):
        return self.for_title(account_id, media_id).entry(account_id, media_id)

    def is_logged(self, account_id: str, media_id: str) -> bool:
        return (self.films.is_logged(account_id, media_id)
                or self.tv.is_logged(account_id, media_id))

    def logged_library_ids(self, account_id: str) -> frozenset:
        return (self.films.logged_library_ids(account_id)
                | self.tv.logged_library_ids(account_id))


# ================================================================== guards

def _clean_stars(value):
    """1–10, or ``None``.  Anything else is *unrated* rather than an error.

    A value that is not a number is refused at the door the way
    ``set_resume`` refuses one, so the failure names the caller.
    """
    if value is None:
        return None
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if n <= 0:
        return None
    return min(n, STAR_HALVES_MAX)


def _clean_enjoyment(value):
    if value is None:
        return None
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if n <= 0:
        return None
    return min(n, ENJOYMENT_MAX)


def _clean_watches(value):
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return WATCH_COUNT_MIN
    return max(WATCH_COUNT_MIN, n)


def _clean_year(value):
    """A year, or ``None``.  Not range-checked, and deliberately.

    The user types this and the app has no business telling them their 16mm
    print is from the wrong century.  What it refuses is a *non-number*, which
    would break every reader that formats it.
    """
    if value is None or value == "":
        return None
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    # A number SQLite cannot bind kills the INSERT, and the rating, the words
    # and the entry go with it because somebody mistyped a year.  Dropping the
    # year is the small loss; dropping the review is not.
    if not (-(2 ** 63) <= n < 2 ** 63):
        return None
    return n
