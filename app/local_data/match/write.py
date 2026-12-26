"""Building ``matched_data.db`` and publishing it atomically.

Match rebuilds the whole library every run, into ``build\\matched_data.build``,
then ``os.replace``s it over the live file.  A failed or cancelled Match cannot
damage the library that is already there.

**Three things are carried forward across that rebuild**, and the third is the
one that gets forgotten:

    matched_pin            user data -- somebody typed it
    matched_user_title     user data -- somebody typed it
    matched_title.added_at *looks* derived, so a from-scratch rebuild looks
                           safe.  It is not: recomputing it makes the entire
                           library newly-added every time Match runs, and any
                           "recently added" row becomes the whole library.

Country and language come from the catalogue's ``wd_country`` / ``wd_language``
tables, not from ``media.country`` / ``media.language``.  Those two columns are
collapsed to a single value by a subquery that orders by ``value_qid`` -- which
sorts as a string, so ``Q1000`` precedes ``Q142`` precedes ``Q30``.  It is a
coin flip, and filtering on it silently drops co-productions.
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from pathlib import Path
from typing import Callable, Iterable

from .. import schema
from .. import store
from ..protocol import Cancelled
from . import versions, wikigenre
from .parse import Guess, normalise

#: Leading articles stripped for `sort_title`.  Kept separate from
#: `parse.normalise` because this one is for display order, not lookup: it
#: preserves case, spacing and punctuation.
_SORT_ARTICLES = ("the ", "a ", "an ")

#: How many of a title's principals are snapshotted **in billing order**.
#: Ten, and it is not a cap on the source: the note that stood here until
#: 2026-08-27 claimed `title_principals` held ten rows at most and that this
#: therefore took all of them.  Measured against this library, a 300-title
#: sample averages **21.4** principals, and IMDb writes them cast first and
#: crew after — so ten took ten actors and cut the crew off entirely.  The
#: director sat past the slice on **278 of the 284** sampled titles that have
#: one, and `matched_title_person` held 103 director rows against 4,447 titles
#: while `library.credits_rows` ranked directors first over nothing.
#:
#: Renamed from `MAX_PEOPLE`, which read as "all the people this title has".
MAX_BILLED_PEOPLE = 10

#: Roles rescued from **past** that cut, because the credits column ranks them
#: above the tail of the cast and billing order will never surface them.
#: Mirrors `library._ROLE_RANK` minus the two cast roles the billing slice
#: already covers; the two lists have to move together.
EXTRA_CREDIT_ROLES = ("director", "writer")

#: A ceiling on that rescue, so a series with a large writing staff cannot
#: multiply the table.  Four is `library.DIRECTOR_SLOTS` 1 plus the three
#: writers a five-row column could reach if a title's cast were short.
MAX_EXTRA_CREDIT_PEOPLE = 4


def first_character(raw) -> str:
    """IMDb's `characters` is a JSON-ish array; take the **first** entry only.

    `["Neo","Thomas Anderson"]` is one person in one part, and a credits row
    288 px wide has space for one name.  Printing both would spend the row on
    an alias nobody asked for.  A malformed value degrades to the raw string
    rather than to nothing: a character IMDb wrote badly is still a character.
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return text
    if isinstance(parsed, list):
        return str(parsed[0]).strip() if parsed else ""
    return str(parsed).strip()


def credit_snapshot(people: Iterable[dict]) -> list:
    """The rows of a title's principals worth carrying into the library.

    The first `MAX_BILLED_PEOPLE` in IMDb's billing order, **plus** up to
    `MAX_EXTRA_CREDIT_PEOPLE` rows from past that cut whose role is in
    `EXTRA_CREDIT_ROLES`.

    Neither the order nor `person_ordering` is rewritten, and that is the
    point of doing the rescue here rather than by re-sorting: `library.
    credits_rows` sorts by role and *then* by arrival, and arrival being IMDb's
    own billing is what keeps the first-billed actor first among actors.  A
    director appended at its real ordering 13 sorts to the top of the column on
    role and cannot disturb the cast below it.
    """
    people = list(people or ())
    rescued = [p for p in people[MAX_BILLED_PEOPLE:]
               if (p.get("person_role") or "") in EXTRA_CREDIT_ROLES]
    return people[:MAX_BILLED_PEOPLE] + rescued[:MAX_EXTRA_CREDIT_PEOPLE]


def added_at_from_files(files: Iterable[dict]) -> str:
    """The earliest ``mtime_ns`` among a title's files, as an ISO second — or
    ``""`` when not one of them has a modification time.

    **Build item 27, and it is the one rail the user asked for by name.**
    Until this existed ``write_titles`` wrote ``previous_added.get(tconst) or
    now``, so on a *first* Match every title in the library was added at the
    same instant and "Recently added" was flat: measured on the live library,
    4,240 of 4,298 titles shared one timestamp and there were **three** distinct
    values in the whole file.

    Falling back to the file's own modification time gives **4,295 distinct
    ``mtime_ns`` values across all 4,298 titles**, spanning 2017-03-07 to the
    morning of the last scan — verified against the live data 2026-08-25, not
    assumed.  Rounded to the ISO second that ``added_at`` stores, 4,284 of them
    remain distinct, which is what the order is actually made of; the fourteen
    ties are files copied in the same second and their order between themselves
    means nothing anyway.

    **Do not reach for ``local_scan_run.started_at``.**  It is the obvious
    alternative and it is worse: on a first scan every file shares epoch 1, so
    it reproduces exactly the flatness this replaces.

    ``min`` and not the main file's own time, because a series' first episode is
    when the show arrived and re-encoding one episode last week did not make the
    show new.  UTC, because ``now`` is UTC and a column holding two zones sorts
    into nonsense at the boundary.
    """
    stamps = [int(f["mtime_ns"]) for f in files
              if f.get("mtime_ns") not in (None, "")]
    if not stamps:
        return ""
    moment = datetime.datetime.fromtimestamp(
        min(stamps) / 1e9, datetime.timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def sort_title_of(title: str) -> str:
    lowered = (title or "").lower()
    for article in _SORT_ARTICLES:
        if lowered.startswith(article):
            return title[len(article):]
    return title or ""


class CarryForwardError(RuntimeError):
    """The previous library holds something unrebuildable that would not read.

    Raised rather than answering with an empty result, because the caller's
    very next move is ``store.publish`` — an ``os.replace`` over the only copy
    of the three things in ``matched_data.db`` that nothing can reconstruct.
    ``schema.py`` calls the first two "user data" outright.  **Answering ``{}``
    to a failed read is indistinguishable from answering ``{}`` to an empty
    table, and the difference is the whole of somebody's hand corrections.**

    ``worker.stage_match`` turns this into an ``Unavailable``, whose contract
    is *a precondition is missing and the message says what to do about it* —
    so every sentence raised here has to carry the way out with it.
    """


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    """Absent and unreadable are different failures, and this is the branch.

    A table that is not there was never written by the build that made this
    file: there is genuinely nothing to carry, and refusing to run over it
    would make the first Match after any schema change impossible.  A table
    that IS there and raises is data at risk.  Everything below turns on it.
    """
    try:
        row = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (name,)).fetchone()
    except sqlite3.Error as exc:
        # ``sqlite3.connect`` does not read the file, so a library that is not
        # a database at all opens cleanly and fails HERE, on the first read.
        # That is the same danger as an unreadable table and takes the same
        # answer: refuse, rather than report "nothing to carry" and replace it.
        raise CarryForwardError(
            "The previous library could not be read (%s). Matching now would "
            "replace it and lose any pinned matches, hand-typed titles and "
            "first-seen dates it holds. Move or rename matched_data.db and run "
            "Match again to rebuild from scratch." % exc) from exc
    return row is not None


def _say(report, msg: str, level: str = "info") -> None:
    if report is not None:
        report(msg, level)


def _carry_table(previous: sqlite3.Connection, build: sqlite3.Connection,
                 table: str, select: str, insert: str, noun: str,
                 report=None) -> int:
    """Move one user-data table across, or refuse the whole run."""
    if not _table_exists(previous, table):
        _say(report, "The previous library has no %s — nothing to carry." % table)
        return 0
    try:
        rows = previous.execute(select).fetchall()
        build.executemany(insert, [tuple(r) for r in rows])
    except sqlite3.Error as exc:
        raise CarryForwardError(
            "The previous library's %s could not be read (%s). Matching now "
            "would replace that file and lose them. Move or rename "
            "matched_data.db and run Match again to rebuild from scratch — "
            "everything else in it is derived and comes back, but this does "
            "not." % (noun, exc)) from exc
    _say(report, "Carried forward %d %s." % (len(rows), noun))
    return len(rows)


#: The three tables only the app writes — ``schema.py``'s "user data".
#: ``carry_forward`` copies them at the start of a run and ``carry_again``
#: copies them a second time at the end, and they are named once, here, so
#: the two copies cannot drift apart table by table.
USER_DECISION_TABLES = (
    ("matched_pin",
     "SELECT pin_scope, pin_key, tconst, {pin_season}, pin_note, created_at "
     "FROM matched_pin",
     "INSERT OR REPLACE INTO matched_pin "
     "(pin_scope, pin_key, tconst, pin_season, pin_note, created_at) "
     "VALUES (?,?,?,?,?,?)",
     "pinned match(es)"),
    ("matched_dismissal",
     "SELECT dismiss_scope, dismiss_key, dismiss_note, created_at "
     "FROM matched_dismissal",
     "INSERT OR REPLACE INTO matched_dismissal "
     "(dismiss_scope, dismiss_key, dismiss_note, created_at) "
     "VALUES (?,?,?,?)",
     "dismissed file(s)"),
    ("matched_user_title",
     "SELECT user_title_id, title_text, year, media_kind, created_at "
     "FROM matched_user_title",
     "INSERT OR REPLACE INTO matched_user_title "
     "(user_title_id, title_text, year, media_kind, created_at) "
     "VALUES (?,?,?,?,?)",
     "hand-typed title(s)"),
)


def carry_forward(build: sqlite3.Connection, live_path: Path,
                  report=None) -> dict[str, str]:
    """Copy user data and ``added_at`` out of the previous library.

    Returns ``{tconst: added_at}`` so the writer can preserve first-seen dates
    for titles that were already owned.

    ``report(msg, level)`` is the worker's emitter, threaded through so the
    counts reach the Manage Data readout: a carry that moved nothing has to
    say so **with a reason**, per the rule that a no-work outcome is a sentence
    and never a silence.
    """
    previous = store.open_matched_read(live_path)
    if previous is None:
        if live_path.exists():
            # The file is there and would not open.  Calling that "no previous
            # library" would publish straight over it on the next line.
            raise CarryForwardError(
                "There is a library at %s but it could not be opened. Matching "
                "now would replace it and lose any pinned matches, hand-typed "
                "titles and first-seen dates it holds. Move or rename that file "
                "and run Match again to rebuild from scratch." % live_path.name)
        _say(report, "No previous library — this is a first Match.")
        return {}

    try:
        # `pin_season` arrived after libraries already existed, and a
        # `CREATE TABLE IF NOT EXISTS` adds a table but never a column -- so
        # the previous file may hold the right table with the wrong shape.
        # Naming a column it does not have would fail the whole carry, and the
        # carry failing stops Match: the one read here that must never be
        # brittle.
        pin_season = ("pin_season"
                      if "pin_season" in schema.table_columns(previous,
                                                              "matched_pin")
                      else "NULL")
        for table, select, insert, noun in USER_DECISION_TABLES:
            _carry_table(previous, build, table,
                         select.format(pin_season=pin_season), insert, noun,
                         report)

        if not _table_exists(previous, "matched_title"):
            _say(report, "The previous library has no matched_title — every "
                         "title's first-seen date starts today.")
            return {}
        try:
            rows = previous.execute(
                "SELECT tconst, added_at FROM matched_title "
                "WHERE added_at IS NOT NULL").fetchall()
        except sqlite3.Error as exc:
            # ``added_at`` is not typed by anyone, but it is not derivable
            # either — it is the first time this library saw the title, and a
            # rebuild that loses it stamps every row with today, which makes
            # §9.13's "Recently added" the whole library: the flatness
            # ``schema.py`` warns about by name.
            raise CarryForwardError(
                "The previous library's first-seen dates could not be read "
                "(%s). Matching now would stamp every title with today and "
                "'Recently added' would become the whole library. Move or "
                "rename matched_data.db and run Match again to start that "
                "history over deliberately." % exc) from exc
        out = {str(r[0]): str(r[1]) for r in rows}
        _say(report, "Carried forward %d first-seen date(s)." % len(out))
        return out
    finally:
        previous.close()


def carry_again(build: sqlite3.Connection, live_path: Path,
                report=None) -> int:
    """Copy the user-decision tables out of the live library a SECOND time,
    immediately before ``store.publish`` — the fix of 2026-09-05.

    ``carry_forward`` runs before scoring, and scoring on a real library takes
    minutes.  In those minutes the app is still up: the Unresolved window and
    Tidy Names write pins and dismissals straight into the live file, and
    Manage Data's gate only disables the two rows that *open* those windows —
    one already open stays fully interactive.  Every decision made in that
    gap landed in the file ``publish`` was about to throw away, and the press
    that made it looked like it worked.

    So the build's three tables are **replaced wholesale** with the live
    file's: a row added during the run arrives, a row cleared during the run
    goes.  The run's own placements were scored against the earlier snapshot
    and are left alone — a pin made mid-run is carried, not applied, and the
    next Match applies it exactly as a pin made a minute after publish would
    be.  The readout says how many rows moved, so a user who did that sees
    the sentence rather than the silence.

    Returns the number of rows the two copies differed by.  A live file that
    will not open here is reported and not fatal: the start-of-run copy is
    already in the build, and refusing to publish would lose the run for the
    sake of decisions that, by definition, could not be read.
    """
    previous = store.open_matched_read(live_path)
    if previous is None:
        if live_path.exists():
            _say(report, "Could not re-read %s before publishing; decisions "
                         "made while Match ran, if any, are not carried."
                 % live_path.name, "warning")
        return 0
    moved = 0
    try:
        for table, select, insert, noun in USER_DECISION_TABLES:
            if not _table_exists(previous, table):
                continue
            pin_season = ("pin_season"
                          if "pin_season" in schema.table_columns(previous,
                                                                  table)
                          else "NULL")
            try:
                fresh = [tuple(r) for r in previous.execute(
                    select.format(pin_season=pin_season)).fetchall()]
                # The build has every column, so its select never needs the
                # NULL stand-in.
                held = [tuple(r) for r in build.execute(
                    select.format(pin_season="pin_season")).fetchall()]
                build.execute("DELETE FROM %s" % table)
                build.executemany(insert, fresh)
            except sqlite3.Error as exc:
                # Not ``CarryForwardError``: the start-of-run copy stands and
                # the run is worth keeping.  Say so and go on.
                _say(report, "Could not re-carry %s before publishing (%s)."
                     % (noun, exc), "warning")
                continue
            # Rows, not counts: a pin re-pointed at another title keeps the
            # count and is still a decision made during the run.
            moved += len(set(fresh) ^ set(held))
        if moved:
            _say(report, "%d %s changed while Match ran — carried into this "
                         "library; the next Match applies them."
                 % (moved, "decision" if moved == 1 else "decisions"))
        return moved
    finally:
        previous.close()


def load_pins(build: sqlite3.Connection) -> dict[str, str]:
    """``{"file:123": tconst}`` -- read before scoring, never overridden by it."""
    out: dict[str, str] = {}
    for row in build.execute(
            "SELECT pin_scope, pin_key, tconst FROM matched_pin "
            "WHERE tconst IS NOT NULL"):
        out[f"{row[0]}:{row[1]}"] = str(row[2])
    return out


# --------------------------------------------------------- decided by a person

def file_pin_key(file_id: int | str) -> str:
    """The ``pin_key`` for one file.  ``file_id`` is already root-unique."""
    return str(file_id)


def folder_pin_key(root_id: str, rel_folder: str) -> str:
    """The ``pin_key`` for a folder: ``"<root_id>/<folder>"``, forward slashes.

    **The root id is part of the key, not context around it.**  A rel_path is
    only unique within its root, and two roots holding a folder of the same
    name is not hypothetical -- ``E:\\Film Archive`` and ``K:\\TV Archive``
    both hold titles named for the same series.  Separators are folded to ``/``
    on the way in so a key written from a path Scan stored with backslashes
    matches one written from the same path with forward slashes; this function
    is the only place either decision is made.
    """
    folder = str(rel_folder or "").replace("\\", "/").strip("/")
    return f"{root_id}/{folder}" if folder else str(root_id)


def _ancestor_folder_keys(root_id: str, rel_path: str) -> list[str]:
    """Every folder key above a file, **deepest first**.

    Deepest first is the whole rule for how folder decisions compose:
    ``Grimm · 2011 - Extras`` dismissed inside ``Grimm · 2011`` pinned to the
    series means the extras are dismissed and everything else is pinned.  A
    shallowest-first search would answer with the outer decision for both.
    """
    parts = str(rel_path or "").replace("\\", "/").split("/")[:-1]
    return [folder_pin_key(root_id, "/".join(parts[:n]))
            for n in range(len(parts), 0, -1)]


def decision_keys(file_id: int, root_id: str, rel_path: str) -> list[str]:
    """Every decision key that could govern this file, **nearest first**.

    ``["file:123", "folder:r2/Grimm · 2011/Extras", "folder:r2/Grimm · 2011"]``
    -- the file's own key, then each folder above it from the deepest up.

    Public because two callers need the same walk and they need it to be the
    same walk.  ``HandDecisions.decide`` asks *what governs this file* while
    Match is scoring; ``match_decisions.decided_items`` asks *which decision
    owns this file* while a person is looking at a list of them.  Those are
    the same question read in opposite directions, and a second spelling of
    the ancestor walk is how the window would come to disagree with the
    matcher about which row a file belongs under.
    """
    keys = ["file:" + file_pin_key(file_id)]
    keys += ["folder:" + k for k in _ancestor_folder_keys(root_id, rel_path)]
    return keys


class HandDecisions:
    """The pins and dismissals a person entered, answered per file.

    One object rather than two dicts because every caller asks both questions
    about the same file, and because the folder walk is the same walk twice.
    """

    def __init__(self, pins: dict[str, str], dismissals: set[str],
                 pinned_seasons: dict | None = None) -> None:
        self._pins = pins              # "file:123" / "folder:r2/Grimm · 2011"
        self._dismissals = dismissals  # the same key space
        #: ``{"<root_id>/<folder>": season}`` -- the folder key WITHOUT the
        #: ``folder:`` prefix, because its only reader is
        #: `folder_pass.place_seasons`, which works in folders and never in the
        #: two-scope key space this class walks.  Same fact, two spellings, and
        #: the boundary between them is here rather than in the caller.
        self.pinned_seasons = pinned_seasons or {}
        self.pin_count = len(pins)
        self.dismissal_count = len(dismissals)
        self.season_count = len(self.pinned_seasons)

    def _keys_for(self, file_id: int, root_id: str, rel_path: str) -> list[str]:
        return decision_keys(file_id, root_id, rel_path)

    def decide(self, file_id: int, root_id: str,
               rel_path: str) -> tuple[str, str | None]:
        """``("pinned", tconst)``, ``("dismissed", None)`` or ``("open", None)``.

        **The nearest decision wins, whichever kind it is.**  The file's own
        decision outranks any folder's, and a deeper folder outranks a shallower
        one -- so the answer is decided by *where* a person made it and never by
        which table it landed in.  Resolving all the pins first and only then
        looking at dismissals would make an outer pin quietly beat an inner
        dismissal, which is the one combination people actually type: pin the
        series, dismiss its Extras.
        """
        for key in self._keys_for(file_id, root_id, rel_path):
            if key in self._dismissals:
                return "dismissed", None
            pinned = self._pins.get(key)
            if pinned:
                return "pinned", pinned
        return "open", None


def load_pinned_seasons(build: sqlite3.Connection) -> dict:
    """``{"<root_id>/<folder>": season}`` for every folder pin that named one.

    Folder scope only.  A season is a property of a folder of episodes; a
    single file pinned on its own already carries its own season in its name,
    and there would be nothing for this to override.
    """
    out: dict = {}
    try:
        rows = build.execute(
            "SELECT pin_key, pin_season FROM matched_pin "
            " WHERE pin_scope = 'folder' AND pin_season IS NOT NULL")
    except sqlite3.Error:
        return out
    for key, season in rows:
        try:
            out[str(key)] = int(season)
        except (TypeError, ValueError):
            continue
    return out


def load_hand_decisions(build: sqlite3.Connection) -> HandDecisions:
    """Read both user-decision tables, before any scoring."""
    pins = load_pins(build)
    seasons = load_pinned_seasons(build)
    dismissals: set[str] = set()
    try:
        for row in build.execute(
                "SELECT dismiss_scope, dismiss_key FROM matched_dismissal"):
            dismissals.add(f"{row[0]}:{row[1]}")
    except sqlite3.Error:
        # A build from a schema that predates the table.  An absent dismissal
        # list is "nothing dismissed", which is the correct reading and the
        # state every library was in before this feature.
        pass
    return HandDecisions(pins, dismissals, seasons)


# ---------------------------------------------------------------- title rows

_MEDIA_COLUMNS = (
    "id, kind, title, original_title, year, end_year, runtime, category, "
    "adult, rating, votes, artwork, overview, qid"
)


def fetch_titles(online_db: Path, tconsts: Iterable[str],
                 should_cancel: Callable[[], bool] | None = None
                 ) -> dict[str, dict]:
    """Pull the snapshot columns for every matched title, plus its many-valued
    genre, country and language sets.

    Done in one pass over a temp table rather than a query per title: a library
    of five thousand titles is five thousand round trips otherwise, and this is
    the only place Match touches the catalogue at scale.
    """
    ids = [t for t in tconsts if t]
    if not ids:
        return {}

    conn = sqlite3.connect(f"file:{online_db}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("CREATE TEMP TABLE want (tconst TEXT PRIMARY KEY)")
        conn.executemany("INSERT OR IGNORE INTO want (tconst) VALUES (?)",
                         [(i,) for i in ids])

        out: dict[str, dict] = {}
        for row in conn.execute(
                f"SELECT {_MEDIA_COLUMNS} FROM media "
                f"WHERE id IN (SELECT tconst FROM want)"):
            out[str(row["id"])] = {
                "tconst": str(row["id"]),
                "media_kind": row["kind"],
                "title_text": row["title"],
                "original_title_text": row["original_title"],
                "year": row["year"],
                "end_year": row["end_year"],
                "runtime_min": row["runtime"],
                "tv_category": row["category"],
                "is_adult": row["adult"],
                "imdb_rating": row["rating"],
                "imdb_votes": row["votes"],
                "artwork_url": row["artwork"],
                "overview_text": row["overview"],
                "wikidata_qid": row["qid"],
                "genres": set(),
                "countries": set(),
                "languages": set(),
                "people": [],
            }

        if should_cancel and should_cancel():
            raise Cancelled()

        # --- the people (§9.7's credits column, §9.11's person popup)
        #
        # **Straight off the RAW `title_principals`, with no derived table in
        # between.**  §10.2's first draft routed this through a `media_person`
        # built by `assemble.py`, and that was dropped on 2026-08-24:
        # `title_principals` is ALREADY one row per person and already carries
        # `ix_principals_t`, so the derived copy would have added ~25–30M rows
        # to an 18 GB file and nothing else.  `title_genre` earns its existence
        # by exploding a comma-joined string; there is nothing here to explode.
        #
        # The rename to `person_role` happens on the way out, in `write_titles`
        # — see the schema for why IMDb's `category` may not travel under that
        # name.
        try:
            people = conn.execute(
                "SELECT p.tconst AS tconst, p.ordering AS ordering,"
                "       p.nconst AS nconst, p.category AS category,"
                "       p.characters AS characters,"
                "       n.primary_name AS primary_name"
                "  FROM title_principals p"
                "  LEFT JOIN name n ON n.nconst = p.nconst"
                " WHERE p.tconst IN (SELECT tconst FROM want)"
                " ORDER BY p.tconst, p.ordering")
        except sqlite3.Error:
            people = ()
        for row in people:
            entry = out.get(str(row["tconst"]))
            if entry is None or not row["nconst"]:
                continue
            entry["people"].append({
                "person_ordering": row["ordering"],
                "nconst": str(row["nconst"]),
                "person_name": row["primary_name"],
                "person_role": row["category"],
                "person_character": first_character(row["characters"]),
            })

        if should_cancel and should_cancel():
            raise Cancelled()

        for row in conn.execute(
                "SELECT tconst, genre FROM title_genre "
                "WHERE tconst IN (SELECT tconst FROM want)"):
            entry = out.get(str(row["tconst"]))
            if entry and row["genre"]:
                entry["genres"].add(str(row["genre"]))

        # The many-valued tables are keyed by Wikidata qid, not tconst, so the
        # join goes through wd_item.  This is the whole reason country and
        # language are recoverable at all after media collapsed them.
        for table, key, bucket in (("wd_country", "label", "countries"),
                                   ("wd_language", "label", "languages")):
            try:
                cur = conn.execute(
                    f"SELECT w.tconst AS tconst, v.{key} AS value "
                    f"  FROM wd_item w JOIN {table} v ON v.qid = w.qid "
                    f" WHERE w.tconst IN (SELECT tconst FROM want)")
            except sqlite3.Error:
                continue
            for row in cur:
                entry = out.get(str(row["tconst"]))
                if entry and row["value"]:
                    entry[bucket].add(str(row["value"]))

        return out
    finally:
        conn.close()


#: What ``versions.episode_versions`` weighs.  Match's placements carry most of
#: it; ``worker`` adds the path, height and length before the write.
VERSION_FIELDS = ("file_id", "rel_path", "season_number", "episode_number",
                  "part_number", "resolution_class", "hdr_format", "width",
                  "height", "duration_s")


def write_titles(build: sqlite3.Connection, titles: dict[str, dict],
                 placements: dict[str, list[dict]],
                 previous_added: dict[str, str], now: str) -> int:
    """Insert one row per owned title, with its derived ownership facts."""
    written = 0
    build.execute("BEGIN")
    for tconst, meta in titles.items():
        files = placements.get(tconst) or []
        if not files:
            continue

        widths = [f["width"] for f in files if f.get("width")]
        best_width = max(widths) if widths else None
        seasons = {f["season_number"] for f in files if f.get("season_number")}
        episodes = [f for f in files if f.get("file_role") == "episode"]
        # An episode held cropped and uncropped is one episode (9.7d).
        spare_versions = sum(len(keyed) - 1 for keyed in
                             versions.episode_versions([
                                 {k: f.get(k) for k in VERSION_FIELDS}
                                 for f in episodes]))
        main_files = [f for f in files if f.get("file_role") in ("main", "episode")]

        year = meta.get("year")
        decade = (int(year) // 10) * 10 if year else None

        build.execute(
            "INSERT OR REPLACE INTO matched_title ("
            " tconst, media_kind, title_text, original_title_text, sort_title,"
            " year, decade, end_year, runtime_min, tv_category, is_adult,"
            " imdb_rating, imdb_votes, artwork_url, overview_text, wikidata_qid,"
            " copy_count, episode_count, season_count, best_width,"
            " best_resolution_class, has_4k_copy, has_hdr_copy, total_bytes,"
            " added_at, match_confidence, match_method"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                tconst, meta.get("media_kind"), meta.get("title_text"),
                meta.get("original_title_text"),
                sort_title_of(meta.get("title_text") or ""),
                year, decade, meta.get("end_year"), meta.get("runtime_min"),
                meta.get("tv_category"), meta.get("is_adult"),
                meta.get("imdb_rating"), meta.get("imdb_votes"),
                meta.get("artwork_url"), meta.get("overview_text"),
                meta.get("wikidata_qid"),
                len(main_files) or len(files),
                len(episodes) - spare_versions, len(seasons),
                best_width,
                max((f.get("resolution_class") or "" for f in files),
                    key=_resolution_rank, default=None) or None,
                1 if any(f.get("resolution_class") == "4k" for f in files) else 0,
                1 if any(f.get("hdr_format") for f in files) else 0,
                sum(int(f.get("size_bytes") or 0) for f in files),
                # Three sources, in this order, and the order is the whole of
                # item 27.  What the library said last time wins, because
                # first-seen is a fact that must survive a rebuild; then the
                # earliest file modification time, which is when the copy
                # actually arrived; and only then ``now``, which is what every
                # title used to get and is why the rail was flat.
                (previous_added.get(tconst)
                 or added_at_from_files(files) or now),
                meta.get("match_confidence"), meta.get("match_method"),
            ),
        )

        for genre in sorted(meta.get("genres") or ()):
            build.execute(
                "INSERT OR IGNORE INTO matched_title_genre (tconst, genre) "
                "VALUES (?,?)", (tconst, genre))
        for country in sorted(meta.get("countries") or ()):
            build.execute(
                "INSERT OR IGNORE INTO matched_title_country (tconst, country) "
                "VALUES (?,?)", (tconst, country))
        for language in sorted(meta.get("languages") or ()):
            build.execute(
                "INSERT OR IGNORE INTO matched_title_language (tconst, language) "
                "VALUES (?,?)", (tconst, language))

        # Billing order, plus the crew rows billing order buries — see
        # ``credit_snapshot``.  They arrive carrying IMDb's own ``ordering``,
        # which is the primary key here, so a director rescued from 13 is
        # stored at 13 and collides with nothing.
        for person in credit_snapshot(meta.get("people")):
            build.execute(
                "INSERT OR REPLACE INTO matched_title_person ("
                " tconst, person_ordering, nconst, person_name, person_role,"
                " person_character) VALUES (?,?,?,?,?,?)",
                (tconst, person["person_ordering"], person["nconst"],
                 person.get("person_name"), person.get("person_role"),
                 person.get("person_character")))

        for f in files:
            build.execute(
                "INSERT OR REPLACE INTO matched_title_file ("
                " tconst, file_id, file_role, season_number, episode_number,"
                " part_number, episode_tconst, episode_title)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (tconst, f["file_id"], f.get("file_role"), f.get("season_number"),
                 f.get("episode_number"), f.get("part_number"),
                 f.get("episode_tconst"), f.get("episode_title")))
        written += 1

    build.execute("COMMIT")
    return written


def write_wikigenres(build: sqlite3.Connection, online_db: Path,
                     titles: dict, placements: dict,
                     report: Callable[[str], None] | None = None) -> int:
    """Snapshot Wikidata's cleaned P136 vocabulary — build item 28, §9.13.

    Called **after** ``write_titles``, and only for titles that were actually
    written: ``titles`` may hold catalogue rows whose files all parked, and a
    label row for a title with no ``matched_title`` row would be a join that
    silently drops on every read.

    Two writes, and only the second is floored — see ``schema.py`` for why.
    The three cleaning rules live in ``wikigenre.py``; nothing about the
    vocabulary is decided here, and nothing about it is decided in
    ``library.py`` at all.
    """
    owned = {t: meta for t, meta in titles.items() if placements.get(t)}
    if not owned:
        return 0
    assignments = wikigenre.fetch_owned(
        online_db, owned.keys(),
        {t: meta.get("title_text") for t, meta in owned.items()})
    if not assignments:
        if report:
            report("wikigenre: no P136 labels reached the owned titles")
        return 0

    imdb_genres = {t: (meta.get("genres") or set()) for t, meta in owned.items()}
    build.execute("BEGIN")
    build.executemany(
        "INSERT OR IGNORE INTO matched_title_wikigenre (tconst, wikigenre) "
        "VALUES (?,?)",
        [(t, label) for t, labels in assignments.items()
         for label in sorted(labels)])
    vocab = wikigenre.vocabulary(assignments, imdb_genres)
    build.executemany(
        "INSERT OR REPLACE INTO matched_wikigenre "
        "(wikigenre, parent_genre, containment_pct, title_count) "
        "VALUES (?,?,?,?)", vocab)
    build.execute("COMMIT")
    if report:
        children = sum(1 for row in vocab if (row[2] or 0) >= CHILD_PCT)
        report("wikigenre: %d label(s) on %d title(s) · "
               "%d admitted (%d child, %d theme)"
               % (len({l for s in assignments.values() for l in s}),
                  len(assignments), len(vocab), children, len(vocab) - children))
    return len(vocab)


#: §9.13's child/theme boundary, and the one number the split turns on.  Kept
#: beside the writer that stores ``containment_pct`` rather than in
#: ``theme.py``, because it is a property of the data and not of the drawing —
#: the same reason §18.8 keeps behaviour constants out of the theme.
CHILD_PCT = 70.0


_RESOLUTION_RANK = {"sd": 0, "720p": 1, "1080p": 2, "4k": 3}


def _resolution_rank(name: str | None) -> int:
    return _RESOLUTION_RANK.get(name or "", -1)


def write_unresolved(build: sqlite3.Connection, rows: list[dict]) -> int:
    """Record every file Match refused to place, with its shortlist.

    The shortlist is the point.  A parked file with no candidates recorded is
    a dead end; a parked file carrying its top five is the input to a manual
    resolution screen that does not have to re-run the whole stage.
    """
    if not rows:
        return 0
    build.execute("BEGIN")
    build.executemany(
        "INSERT OR REPLACE INTO matched_unresolved_file ("
        " file_id, guess_title, guess_year, guess_kind, reject_reason,"
        " best_score, candidates_json) VALUES (?,?,?,?,?,?,?)",
        [(r["file_id"], r.get("guess_title"), r.get("guess_year"),
          r.get("guess_kind"), r.get("reject_reason"), r.get("best_score"),
          json.dumps(r.get("candidates") or [], separators=(",", ":")))
         for r in rows],
    )
    build.execute("COMMIT")
    return len(rows)


def episode_map(online_db: Path, tconsts) -> dict:
    """``{series_tconst: {(season, episode), …}}`` -- every episode the
    catalogue lists for each series.  What `worker.absolute_episodes_placed`
    reads a bare number against.  An unreadable catalogue raises rather
    than returning an empty map, for the reason `episode_tconst_lookup`
    gives at length: an empty answer and a broken catalogue must not look
    alike."""
    wanted = [str(t) for t in tconsts if t]
    if not wanted:
        return {}
    conn = sqlite3.connect(f"file:{online_db}?mode=ro", uri=True, timeout=30)
    try:
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("CREATE TEMP TABLE want_series (parent TEXT)")
        conn.executemany("INSERT INTO want_series (parent) VALUES (?)",
                         [(t,) for t in wanted])
        out: dict = {}
        for parent, season, episode in conn.execute(
                "SELECT e.parent_tconst, e.season_number, e.episode_number"
                "  FROM title_episode e"
                "  JOIN want_series w ON w.parent = e.parent_tconst"
                " WHERE e.season_number IS NOT NULL"
                "   AND e.episode_number IS NOT NULL"):
            out.setdefault(str(parent), set()).add((int(season), int(episode)))
        return out
    finally:
        conn.close()


def episode_tconst_lookup(online_db: Path,
                          wanted: list[tuple[str, int, int]],
                          report=None) -> dict:
    """Resolve ``(series, season, episode)`` to the episode's own IMDb id **and
    its name**.

    ``media`` deliberately excludes ``tvEpisode`` -- eight of IMDb's twelve
    million titles -- so the series is what the library holds and the episode
    id has to come from the raw ``title_episode`` table.  An episode that does
    not resolve is not an error: the file still attaches to the series, it just
    cannot say which episode it is.

    **The name comes back in the SAME query, and that is deliberate.** §9.7's
    picker needs `S2 E7 · NEGRO Y AZUL`, and the obvious way to get it is a
    second lookup keyed by the id this one returns.  That is the shape
    ``still_source`` was rewritten to destroy: two lookups that are *supposed*
    to agree eventually do not, and the failure looks random.  ``title`` is
    keyed by tconst, so the join is free — and `tvEpisode` rows are excluded
    from ``media``, **not** from ``title``, which is what makes it possible at
    all.

    Returns ``{(parent, season, episode): (tconst, primary_title)}``.
    """
    if not wanted:
        return {}
    conn = sqlite3.connect(f"file:{online_db}?mode=ro", uri=True, timeout=30)
    try:
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("CREATE TEMP TABLE want_ep "
                     "(parent TEXT, season INTEGER, episode INTEGER)")
        conn.executemany(
            "INSERT INTO want_ep (parent, season, episode) VALUES (?,?,?)", wanted)
        out = {}
        for parent, season, episode, tconst, name in conn.execute(
                "SELECT e.parent_tconst, e.season_number, e.episode_number, "
                "       e.tconst, t.primary_title "
                "  FROM title_episode e "
                "  JOIN want_ep w ON w.parent = e.parent_tconst "
                "                AND w.season = e.season_number "
                "                AND w.episode = e.episode_number "
                "  LEFT JOIN title t ON t.tconst = e.tconst"):
            out[(str(parent), int(season), int(episode))] = (
                str(tconst), str(name) if name else "")
        return out
    except sqlite3.Error as exc:
        # **This is not the same answer as "no episode resolved", and it used
        # to be indistinguishable from it.**  An older catalogue, a dropped
        # ``title`` table, a file deleted mid-run all land here and return the
        # empty dict the caller reads as "nothing matched" — at which point
        # every ``episode_tconst`` and ``episode_title`` in the library is
        # NULL, §9.7's picker can no longer name an episode, and Match reports
        # a completely successful run.  The docstring above says an episode
        # that does not resolve is not an error; a catalogue that cannot be
        # read is a different sentence and now gets one.
        _say(report, "episode ids: none resolved — the catalogue could not be "
                     "read (%s). Episodes still attach to their series, but "
                     "cannot name themselves." % exc, "warn")
        return {}
    finally:
        conn.close()
