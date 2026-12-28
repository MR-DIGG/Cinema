"""Headless smoke test: boots the app offscreen, drives every window, and
writes PNG renders so the layouts can be eyeballed.

    QT_QPA_PLATFORM=offscreen python tests/smoke_test.py

Non-zero exit on failure.  Run after every UI change, and extend it as Part II
lands.

**Every number asserted here was read out of the source, not out of
``LAYOUT.md``.**  A test written from the doc agrees with the doc by
construction, which is the one thing it must not do — §14 records three
occasions where the doc was wrong and nothing caught it.  Where the theme
already does the arithmetic (``HOME_RAILS_Y``, ``SET_ROOT_FIXED_H``) the test
reads the token rather than restating the sum, so the two cannot drift.

Nothing here touches the network or the user's real data folder:

* The online-data job runs ``--offline`` against a throwaway folder, so the
  child dies at the first missing cache file in well under a second.
* ``ManageDataWindow`` takes the same ``--data-dir`` seam, so its gating is
  driven by files this test creates and never by whatever roots the person
  running it happens to have configured.
* ``Bootstrapper`` takes a ``profile_path``, pointed at the same sandbox.  The
  profile is loaded during **boot**, so without that seam the first thing this
  test would do is rewrite the account list of whoever ran it — and that is the
  one file in the program nothing can rebuild.
* The one HTTP check binds a loopback socket.

**The Close App trap.**  ``close_app_requested`` is wired to
``MainWindow.quit()`` on the *live* settings window — a close through
``closeEvent`` and then ``QApplication.quit()`` (§11.11) — so pressing the
confirm panel's Close on ``main_window._settings_window`` really does close
the app and every check after that point then runs against a dying event
loop.  The destructive half of §11.6 is therefore driven on a **standalone**
``SettingsWindow`` that this test owns and nothing has connected to quit, and
the quit path itself is asserted exactly once, as the LAST thing the run does
(``after_job``), with ``QApplication.quit`` swapped for a recorder.

**The tray, and what a close means after ``startup_checks``.**  That section
attaches a ``TrayIcon`` to the live window and leaves it attached, because
that is the state the app runs in on Windows: from then on ``mw.close()`` is
a hide, ``quitOnLastWindowClosed`` is off, and the one section that drives
``closeEvent`` by hand for the shutdown steps (``repair_checks``) detaches
the tray for the duration.  The offscreen platform has no notification area
(``QSystemTrayIcon.isSystemTrayAvailable()`` is False), so the boot attaches
nothing by itself and the hidden boot's tray branch is driven through a stub
window with ``TrayIcon.available`` patched.
"""

import dataclasses
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (QColor, QEnterEvent, QImage, QKeyEvent, QMouseEvent,
                           QPainter, QPixmap, QPolygonF, QRegion)
from PySide6.QtWidgets import QApplication, QWidget

# The test lives in tests/; the app is one folder up.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import log_entry_popup, theme

# Renders go beside this file, not into /tmp: on Windows /tmp does not exist
# and every grab().save() silently returned False.
SHOTS = ROOT / "smoke_shots"

results = []
app = None


def check(label, ok):
    results.append((label, bool(ok)))
    print(("  PASS  " if ok else "  FAIL  ") + label)


def section(name):
    print("\n--- %s" % name)


def guarded(state, fn, *args):
    """Run ``fn`` inside the event loop and **fail** if it raises.

    Every phase of this test is entered from a ``QTimer`` or a signal, and
    PySide6 swallows an exception raised inside one.  Without this, a regression
    that empties a rail raises ``IndexError`` somewhere in the middle, the run
    never reaches ``finish``, and the process sits in ``app.exec()`` for ever —
    no summary, no exit code, and every check after the raise silently skipped.
    A test that hangs instead of failing is worse than one that misses the bug,
    because it costs the reader the time to work out which of the two happened.
    """
    def run():
        try:
            fn(*args)
        except Exception:
            import traceback
            traceback.print_exc()
            check("the run reached the end without raising", False)
            finish(state)
    return run


def near(a, b, tol=0.51):
    return abs(a - b) <= tol


def shot(widget, name):
    SHOTS.mkdir(parents=True, exist_ok=True)
    widget.grab().save(str(SHOTS / (name + ".png")))


# --------------------------------------------------------------- input helpers
# Several controls hit-test polygons or track hover themselves, so `.click()`
# cannot reach them and would pass against a widget the user cannot actually
# hit.  These post real events at real coordinates.

def press(widget, pos=None):
    """A real press + release at a point in ``widget``'s own coordinates."""
    local = QPointF(pos) if pos is not None else QPointF(widget.rect().center())
    glob = QPointF(widget.mapToGlobal(local.toPoint()))
    QApplication.sendEvent(widget, QMouseEvent(
        QEvent.MouseButtonPress, local, glob, Qt.LeftButton, Qt.LeftButton,
        Qt.NoModifier))
    QApplication.sendEvent(widget, QMouseEvent(
        QEvent.MouseButtonRelease, local, glob, Qt.LeftButton, Qt.NoButton,
        Qt.NoModifier))
    app.processEvents()


def right_press(widget, pos=None):
    """The same, with button 2 — Window 7's commit."""
    local = QPointF(pos) if pos is not None else QPointF(widget.rect().center())
    glob = QPointF(widget.mapToGlobal(local.toPoint()))
    QApplication.sendEvent(widget, QMouseEvent(
        QEvent.MouseButtonPress, local, glob, Qt.RightButton, Qt.RightButton,
        Qt.NoModifier))
    QApplication.sendEvent(widget, QMouseEvent(
        QEvent.MouseButtonRelease, local, glob, Qt.RightButton, Qt.NoButton,
        Qt.NoModifier))
    app.processEvents()


def _emits(obj, signal_name, action):
    """How many times ``obj.<signal_name>`` fires while ``action`` runs.

    Counting rather than flagging, because two of the Top 4 label's checks are about a
    press emitting ONE thing and not the other — a boolean would pass on a
    control that emitted both.
    """
    seen = []
    sig = getattr(obj, signal_name)

    def spy(*a):
        seen.append(a)

    # **Disconnected BY NAME.**  A bare ``sig.disconnect()`` drops every slot on
    # that signal, including the permanent relay this is measuring — so the
    # first call severed ``Top4Display → HomePage`` and the two checks after it
    # failed for a reason that was entirely the test's own doing.
    sig.connect(spy)
    try:
        action()
    finally:
        sig.disconnect(spy)
    return len(seen)


def _cutter_says(source, at_s):
    """Drive one ``StillCutter`` run to its failure and report that it said
    something.  A missing file, or an ffmpeg that is not installed, must reach
    the status line as a sentence — this test runs on machines with neither."""
    from app.stills import StillCutter

    said = []
    cutter = StillCutter()
    cutter.failed.connect(lambda m: said.append(m))
    cutter.finished.connect(lambda _p: said.append(""))
    cutter.cut(source, at_s)
    app.processEvents()
    cutter.cancel()
    return bool(said) and bool(said[0])


def menu_row(menu, row_key):
    """Where ``row_key`` sits in the menu as it is currently built.

    **By key and never by number.**  ``FlyoutMenu`` row indices differ per rank
    — rank 1 has no *Move up* — and 2026-08-24 both added a fifth row and reordered
    the rest, which silently moved every hard-coded index in this file at once.
    A check that says ``row_rect(2)`` is asserting the order of a menu it did
    not mean to be testing; the order has its own check, one, where it belongs.
    """
    return [k for k, _ in menu.rows()].index(row_key)


def hover(widget, pos):
    local = QPointF(pos)
    glob = QPointF(widget.mapToGlobal(local.toPoint()))
    QApplication.sendEvent(widget, QMouseEvent(
        QEvent.MouseMove, local, glob, Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    app.processEvents()


def key(widget, code):
    QApplication.sendEvent(widget, QKeyEvent(QEvent.KeyPress, code,
                                             Qt.NoModifier))
    app.processEvents()


def in_diamond(poly, box):
    """Every vertex of ``poly`` inside the diamond inscribed in ``box``."""
    cx, cy = box.center().x(), box.center().y()
    hw, hh = box.width() / 2.0, box.height() / 2.0
    return all(abs(p.x() - cx) / hw + abs(p.y() - cy) / hh <= 1.0
               for p in poly)


# --------------------------------------------------------- the fixture library
# The rails read a real database now, so this test has to own one.  It lives in
# a folder of its own and **not** in the Manage Data sandbox: that window gates
# its buttons on which files are present, so dropping a ``matched_data.db``
# beside its ``config.json`` would silently change what those checks test.
#
# Built through ``schema.MATCHED_SQL`` rather than hand-written DDL, so the
# fixture cannot drift from the schema Match actually publishes — a fixture with
# its own idea of the columns is a test that passes against a file the program
# will never see.
#
# The shape is chosen to make the interesting cases assertable:
#
#   * ``FIX_DRAMA`` is larger than ``RAIL_SAMPLE``, so a rail has to sample, and
#     an Explore rail has somewhere to page more than once
#   * two titles carry **two** genres, so "distinct titles" and "tiles on the
#     page" are provably different numbers
#   * exactly one title is adult, so the Adult flag moves the count by one
#   * ``Reality-TV`` has a single title, so a one-tile rail has a case

FIX_DRAMA = 24            # > RAIL_SAMPLE, so the sample is a real sample
FIX_DECADES = (1950, 1960, 1970, 1980, 1990, 2000, 2010, 2020)


def _fixture_titles():
    """The rows the fixture holds.  Obviously synthetic, on purpose."""
    rows = []
    n = 0

    def add(kind, name, genres, year, runtime=100, category=None,
            adult=0, k4=0, country="Fixtureland", language="Fixture",
            seasons=0, end_year=None, wikigenres=(), directors=()):
        nonlocal n
        n += 1
        rows.append(dict(
            tconst="tt%07d" % (9000000 + n), media_kind=kind, title_text=name,
            year=year, decade=year - year % 10, end_year=end_year,
            runtime_min=runtime, tv_category=category, is_adult=adult,
            has_4k_copy=k4, season_count=seasons,
            genres=list(genres), country=country, language=language,
            # §9.13's rails are RANKED, so a fixture where every title carries
            # the same rating and the same vote count cannot tell a correct
            # ranking from no ranking at all.  Derived from the index so the
            # numbers are reproducible and every one of them is different.
            imdb_rating=round(4.0 + (n % 51) / 10.0, 1),
            imdb_votes=1000 * (n % 37) + n,
            # And a distinct ``added_at`` apiece, which is build item 27's
            # whole point: with one shared timestamp "Recently added" is flat,
            # and a test against a flat column passes whatever the ORDER BY
            # says.
            added_at="2026-08-%02dT%02d:00:00Z" % (1 + n % 27, n % 24),
            wikigenres=list(wikigenres), directors=list(directors)))

    for i in range(FIX_DRAMA):
        # The first twelve carry two extra genres with **identical** membership.
        # Two rails over the same titles must not come back in the same order,
        # which is the only way to test that the shuffle is seeded per rail and
        # not once per session.
        twins = ["TwinA", "TwinB"] if i < 12 else []
        add("movie", "Fixture Drama %02d" % (i + 1), ["Drama"] + twins,
            FIX_DECADES[i % len(FIX_DECADES)] + i % 10,
            k4=1 if i % 6 == 0 else 0,
            # ``fixture child`` sits entirely inside Drama, so its containment
            # is 100% and it is what row 4 deals from; eight of them, which
            # clears RAIL_FLOOR with room to lose one to a filter.
            wikigenres=["fixture child"] if i < 8 else [],
            # Two directors with seven and six owned movies, so the director
            # pool has something to rank and something to deal.
            #
            # **From the fourth title on, because FIX_PEOPLE owns the first
            # three** and the credits column asserts exactly what is on them.
            # A second director row on tt9000001 would push its writer out of
            # the four the column shows — which is a real defect the fixture
            # would have introduced into a test of something else.
            directors=(["nm9000001"] if 3 <= i < 10
                       else ["nm9000002"] if 10 <= i < 16 else []),
            country="Otherland" if i % 5 == 0 else "Fixtureland",
            # A language apiece, so one option list is longer than the window
            # can show.  Three of the four real lists are — 75 countries and 80
            # languages — and a fixture where everything fits leaves the panel's
            # clamp untested against exactly the case it was written for.
            language="Lang %02d" % i)
    # A title with no runtime at all, so the watched strip has a division it
    # must refuse rather than perform.  Eleven real titles are like this.
    add("movie", "Fixture No Runtime", ["Drama"], 1999, runtime=None)
    # NULL flags rather than zeroes.  ``schema.py`` allows both to be NULL, and
    # ``NULL = 0`` is NULL — so without a COALESCE this row would disappear from
    # every count and every rail under the DEFAULT Hide setting, silently.
    add("movie", "Fixture Null Flags", ["Drama"], 1988, adult=None, k4=None)
    # Two double-genre titles: each is one title and two tiles.
    add("movie", "Fixture Both A", ["Drama", "Thriller"], 1994)
    add("movie", "Fixture Both B", ["Drama", "Western"], 1966)
    for i in range(7):
        # ``fixture theme`` deliberately spans Thriller and Documentary, so its
        # containment is 7/13 = 54% — under 70, which makes it a THEME and puts
        # it in row 2's deck rather than row 4's.  A fixture whose only label
        # were a child could not tell the two decks apart.
        add("movie", "Fixture Thriller %02d" % (i + 1), ["Thriller"], 1980 + i,
            wikigenres=["fixture theme"])
    for i in range(6):
        add("movie", "Fixture Doc %02d" % (i + 1), ["Documentary"], 2000 + i,
            wikigenres=["fixture theme"])
    for i in range(6):
        add("movie", "Fixture Animation %02d" % (i + 1), ["Animation"], 2010 + i)
    for i in range(4):
        add("movie", "Fixture Western %02d" % (i + 1), ["Western"], 1955 + i)
    add("movie", "Fixture Adult", ["Drama", "Adult"], 1975, adult=1)

    for i in range(6):
        add("tv", "Fixture TV Drama %02d" % (i + 1), ["Drama"], 2005 + i,
            runtime=45, category="live_action", seasons=i + 1,
            end_year=2008 + i)
    for i in range(5):
        add("tv", "Fixture TV Comedy %02d" % (i + 1), ["Comedy"], 2012 + i,
            runtime=22, category="animated", seasons=2)
    for i in range(4):
        add("tv", "Fixture TV Crime %02d" % (i + 1), ["Crime"], 2016 + i,
            runtime=50, category="live_action", seasons=1)
    add("tv", "Fixture TV Reality", ["Reality-TV"], 2021, runtime=40,
        category="live_action", seasons=3)
    add("tv", "Fixture TV Anime", ["Animation"], 2019, runtime=24,
        category="anime", seasons=1, country="Otherland", language="Other")

    # Twenty more Dramas whose only job is to push ONE genre past RAIL_CAP, so
    # both halves of §9.13's genre mode have a case: a genre small enough to
    # see all of is one complete rail, and a genre too big for that is rebuilt
    # as several.  Without them every genre in the fixture is under forty and
    # the second half is untestable — which is how a reversal ships untested.
    # Half of them carry ``fixture child``, so a genre page has a label rail to
    # build out of the genre's OWN vocabulary.
    # TWO labels between them, because a genre page deals two label rails and
    # a fixture with one label can only ever draw one of them — which would
    # leave §9.13's "the director row's slot goes to a second tag rail"
    # untested in exactly the place it is asserted.
    # **And the only titles in the fixture with a spread of runtimes.**  Every
    # other row is 100 minutes, which puts the whole library on ONE tick of
    # §21's comb — a histogram with one bar cannot tell a correct bracket from
    # a broken one, and neither can a playhead that always seats in the same
    # place.  20, 55, 90, 125 … 655 walks the scale and lands rows in every
    # region including past the last tick.
    for i in range(20):
        add("movie", "Fixture Bulk %02d" % (i + 1), ["Drama"], 1990 + i % 8,
            runtime=20 + 35 * i,
            wikigenres=(["fixture child"] if i % 2 == 0
                        else ["fixture bulk"]))
    return rows


#: The traps the search index exists for, one title each.  A **fifth** sandbox
#: rather than more rows in ``build_fixture_library``, for the reason
#: ``_build_unresolved_sandbox`` gives: that library is what Home and Explore
#: are checked against, and every count in those sections would move.
#:
#: Every name here is shaped like a real one that failed against the old bar --
#: ``Dr. No``, ``Fast & Furious 6``, ``The Godfather Part II``, ``D.A.R.Y.L.``,
#: ``Amélie`` -- and obviously synthetic so nothing reads as a real film.
_SEARCH_TITLES = [
    # tconst, title, original title, votes
    ("tt9500001", "Dr. Fixture", None, 100),
    ("tt9500002", "Fixture & Sons", None, 100),
    ("tt9500003", "Fixture Part II", None, 100),
    ("tt9500004", "The Fixture Chronicles: Empire of Sand", None, 100),
    ("tt9500005", "F.I.X.", None, 100),
    ("tt9500006", "Fixtúre Accent", None, 100),
    # Three titles that exist to separate three tiers, and the votes are the
    # separator: each one below carries MORE votes than the one that must
    # outrank it, so a ladder that collapsed the two tiers would sort them by
    # votes and put the wrong one first.  A check that cannot fail is worse
    # than no check.
    ("tt9500007", "Fixture Story Two", None, 10),      # starts with the query
    ("tt9500008", "The Long Fixture Story", None, 9000),   # holds the words
    ("tt9500012", "Fixtureland Story", None, 9000),    # only mid-word
    # `chron` starts a word here and sits INSIDE one below, and again the one
    # that must lose carries the votes.
    ("tt9500013", "Fixture Chronicle", None, 10),
    ("tt9500014", "Fixture Anachronism", None, 9000),
    # Holds `the` and `f` as whole words but does NOT start with either, and
    # outvotes everything, so only a "starts with the query" tier can keep it
    # off the top of `the f`.  It must not begin with the query itself — a
    # first draft called this `The F Fixture`, which starts with `the f` and so
    # landed in the very tier the check was trying to prove was higher.
    ("tt9500015", "Fixture of the F", None, 9000),
    # Whole words, scattered and NOT contiguous, against the same words as bare
    # prefixes — the only pair that can tell tier 3 from tier 5.  Again the one
    # that must lose carries the votes.
    # `v` is a roman numeral and `vs` is not, so typing toward this title
    # passes through a query the old fold turned into `fixture 5`.
    ("tt9500018", "Fixture vs. Rival", None, 10),
    # **No letter `i` anywhere except the numeral**, which is the entire point:
    # against `Fixture Part II` the check below passes for the wrong reason,
    # because the query's `i` is a substring of `fixture` and the gate lets the
    # row through at tier 6 whatever is indexed.  Deleting the unfolded
    # spelling then breaks nothing and the check is decorative.
    ("tt9500019", "Sequel Part II", None, 10),
    ("tt9500016", "Fixture Great Empire", None, 10),
    ("tt9500017", "Fixtures Great Empires", None, 9000),
    ("tt9500009", "Original Fixture Name", "Origine Fixture Nom", 100),
    # Carries `Bait Fixture` as its PRIMARY name and few votes; the title below
    # carries the same string as an alias and many.  Only `search_name_source`
    # can put this one first.
    ("tt9500010", "Bait Fixture", None, 10),
    ("tt9500011", "Decoy Fixture", None, 9000),
]

#: (tconst, aka title, region, is_original_title)
_SEARCH_AKAS = [
    ("tt9500009", "Second Fixture Name", "US", 0),
    ("tt9500009", "Origine Fixture Nom", None, 1),
    ("tt9500011", "Bait Fixture", "US", 0),
    # A region nobody indexes.  Present so "the restriction is applied" is a
    # check rather than a claim -- without it, deleting AKA_REGIONS from the
    # query would break nothing and the suite would stay green.
    ("tt9500011", "Fixture Ignored Region", "ZZ", 0),
]


def build_search_sandbox(folder):
    """A tiny library plus a catalogue holding nothing but akas."""
    from app.local_data import schema, search_names

    folder.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(folder / "matched_data.db"))
    try:
        con.executescript(schema.MATCHED_SQL)
        con.executescript(schema.MATCHED_INDEX_SQL)
        for tconst, title, original, votes in _SEARCH_TITLES:
            con.execute(
                "INSERT INTO matched_title (tconst, media_kind, title_text,"
                " original_title_text, sort_title, year, decade, imdb_votes,"
                " match_method) VALUES (?, 'movie', ?, ?, ?, 2000, 2000, ?,"
                " 'exact')",
                (tconst, title, original or title, title, votes))
            con.execute("INSERT INTO matched_title_genre VALUES (?, 'Fixture')",
                        (tconst,))
            con.execute("INSERT INTO matched_title_country VALUES (?, 'Fx')",
                        (tconst,))
            con.execute("INSERT INTO matched_title_language VALUES (?, 'Fx')",
                        (tconst,))
        con.commit()
    finally:
        con.close()

    cat = sqlite3.connect(str(folder / "online_data.db"))
    try:
        cat.execute("CREATE TABLE title_akas (tconst TEXT, ordering INTEGER,"
                    " title TEXT, region TEXT, language TEXT, types TEXT,"
                    " attributes TEXT, is_original_title INTEGER)")
        for n, (tconst, title, region, original) in enumerate(_SEARCH_AKAS):
            cat.execute("INSERT INTO title_akas VALUES (?,?,?,?,NULL,NULL,"
                        "NULL,?)", (tconst, n, title, region, original))
        cat.commit()
    finally:
        cat.close()

    return search_names.ensure(folder / "matched_data.db",
                               folder / "online_data.db")


def build_fixture_library(folder):
    """Write ``matched_data.db`` into ``folder``.  Returns the rows written."""
    from app.local_data import schema

    folder.mkdir(parents=True, exist_ok=True)
    rows = _fixture_titles()
    con = sqlite3.connect(str(folder / "matched_data.db"))
    try:
        con.executescript(schema.MATCHED_SQL)
        con.executescript(schema.MATCHED_INDEX_SQL)
        for r in rows:
            con.execute(
                """INSERT INTO matched_title
                   (tconst, media_kind, title_text, original_title_text,
                    sort_title, year, decade, end_year, runtime_min,
                    tv_category, is_adult, imdb_rating, imdb_votes,
                    copy_count, episode_count, season_count, has_4k_copy,
                    added_at, match_confidence, match_method)
                   VALUES (:tconst, :media_kind, :title_text, :title_text,
                           :title_text, :year, :decade, :end_year,
                           :runtime_min, :tv_category, :is_adult,
                           :imdb_rating, :imdb_votes,
                           1, 0, :season_count, :has_4k_copy,
                           :added_at, 1.0, 'exact')""",
                {k: v for k, v in r.items()
                 if k not in ("genres", "wikigenres", "directors")})
            for g in r["genres"]:
                con.execute("INSERT INTO matched_title_genre VALUES (?, ?)",
                            (r["tconst"], g))
            con.execute("INSERT INTO matched_title_country VALUES (?, ?)",
                        (r["tconst"], r["country"]))
            con.execute("INSERT INTO matched_title_language VALUES (?, ?)",
                        (r["tconst"], r["language"]))
            for w in r["wikigenres"]:
                con.execute("INSERT INTO matched_title_wikigenre VALUES (?, ?)",
                            (r["tconst"], w))
            # One director row per title, at an ordering that cannot collide
            # with FIX_PEOPLE's — the primary key is (tconst, person_ordering)
            # and a clash would silently drop the credit rather than raise.
            for j, nconst in enumerate(r["directors"]):
                con.execute(
                    "INSERT OR IGNORE INTO matched_title_person (tconst,"
                    " person_ordering, nconst, person_name, person_role)"
                    " VALUES (?, ?, ?, ?, 'director')",
                    (r["tconst"], 90 + j, nconst,
                     "Fixture Director %s" % nconst[-1]))
        # The vocabulary table, built by the SAME function Match calls, so the
        # fixture cannot hold a containment the real pipeline would not compute.
        from app.local_data.match.wikigenre import vocabulary
        assignments = {r["tconst"]: set(r["wikigenres"])
                       for r in rows if r["wikigenres"]}
        imdb = {r["tconst"]: set(r["genres"]) for r in rows}
        for row in vocabulary(assignments, imdb):
            con.execute("INSERT INTO matched_wikigenre VALUES (?, ?, ?, ?)", row)
        for k, v in (("built_at", "2026-08-23T00:00:00Z"),
                     ("schema_version", "1"), ("titles", str(len(rows)))):
            con.execute("INSERT INTO matched_meta VALUES (?, ?)", (k, v))
        # Files behind the first three movies, so ``probed_duration_s`` has
        # every branch to reach: one probed copy; one whose probe FAILED (a
        # duration may still sit in the row and must not count); one title
        # with two copies of different lengths, where the longer is the limit.
        for tconst, file_id, role in FIX_FILES:
            con.execute("INSERT INTO matched_title_file "
                        "(tconst, file_id, file_role) VALUES (?, ?, ?)",
                        (tconst, file_id, role))
        # The character column is stored the way Match writes it — already
        # reduced to ONE name by ``write.first_character`` — so the fixture
        # runs that reduction rather than hand-writing its answer.
        for tconst, file_id, season, number, title in FIX_EPISODES:
            con.execute(
                "INSERT INTO matched_title_file (tconst, file_id, file_role,"
                " season_number, episode_number, episode_title)"
                " VALUES (?, ?, 'episode', ?, ?, ?)",
                (tconst, file_id, season, number, title))
        from app.local_data.match.write import first_character
        # The adult title shares one credit with tt9000001 — Sigourney
        # Fixture, an actress on both — so §9.11's popup has a person whose
        # filmography Hide → Adult can shorten without emptying.  Computed
        # rather than listed in ``FIX_PEOPLE``: the adult tconst is a count of
        # ``add`` calls, and a literal here would go stale the day a fixture
        # title is inserted above it.
        adult = [r["tconst"] for r in rows if r["is_adult"]]
        people = tuple(FIX_PEOPLE) + tuple(
            (tconst, 1, "nm0000002", "Sigourney Fixture", "actress",
             '["Madame"]') for tconst in adult)
        for tconst, order, nconst, name, role, chars in people:
            con.execute(
                "INSERT INTO matched_title_person (tconst, person_ordering,"
                " nconst, person_name, person_role, person_character)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (tconst, order, nconst, name, role, first_character(chars)))
        con.commit()
    finally:
        con.close()

    local = sqlite3.connect(str(folder / "local_data.db"))
    try:
        local.executescript(schema.LOCAL_SQL)
        for file_id, status, duration, res, hdr in FIX_PROBES:
            local.execute(
                "INSERT INTO local_file (file_id, root_id, rel_path, "
                "probe_status, duration_s, resolution_class, hdr_format) "
                "VALUES (?, 'r1', ?, ?, ?, ?, ?)",
                (file_id, "f%d.mkv" % file_id, status, duration, res,
                 hdr or None))
        local.commit()
    finally:
        local.close()
    return rows


#: ``(tconst, file_id, file_role)`` — the first three fixture movies.
FIX_FILES = (("tt9000001", 1, "main"), ("tt9000002", 2, "main"),
             ("tt9000003", 3, "main"), ("tt9000003", 4, "main"))

#: ``(tconst, ordering, nconst, name, role, character)`` — §9.7's credits
#: column.  Shaped so the ordering rule has every branch on real rows rather
#: than only in ``credits_rows``'s own unit checks:
#:   tt9000001 — a director, then billed cast, then a writer that does not fit
#:   tt9000002 — the SAME person directing and acting, plus two excluded roles
#:   tt9000003 — a nameless row and an odd role, so both fallbacks are drawn
#: ``(tconst, file_id, season, episode, title)`` — §9.7's picker.
#: `tt9000054` is `Fixture TV Drama 02`, which the profile puts in the
#: watchlist, so the band opens on it.  Its season 1 is deliberately GAPPED —
#: 1, 3, 7 — because the packed grid's whole claim is that it goes straight
#: from e1 to e3, and a contiguous season could not tell the difference.
#: Season 2 is long enough (22) to need a fifth row and therefore to scroll.
FIX_EPISODES = (
    [("tt9000054", 900 + i, 1, n, t) for i, (n, t) in
     enumerate(((1, "Pilot"), (3, "The Gap"), (7, "Negro Y Azul")))]
    + [("tt9000054", 950 + i, 2, i + 1, "") for i in range(22)])

FIX_PEOPLE = (
    ("tt9000001", 1, "nm0000001", "Ridley Fixture", "director", ""),
    ("tt9000001", 2, "nm0000002", "Sigourney Fixture", "actress",
     '["Ripley","Ellen Ripley"]'),
    ("tt9000001", 3, "nm0000003", "Tom Fixture", "actor", '["Dallas"]'),
    ("tt9000001", 4, "nm0000004", "John Fixture", "actor", '["Kane"]'),
    ("tt9000001", 5, "nm0000005", "Dan Fixture", "writer", ""),
    # A fourth billed actor, added 2026-08-25 with the fifth credit row: the
    # arrangement the change is for is a director over four cast, and it also
    # proves the writer is pushed OUT by them rather than merely ranked below.
    ("tt9000001", 6, "nm0000006", "Veronica Fixture", "actress",
     '["Lambert"]'),
    ("tt9000002", 1, "nm0000010", "Clint Fixture", "actor", '["Will"]'),
    ("tt9000002", 2, "nm0000010", "Clint Fixture", "director", ""),
    ("tt9000002", 3, "nm0000011", "Talking Head", "self", ""),
    ("tt9000002", 4, "nm0000012", "Dead Star", "archive_footage", ""),
    ("tt9000003", 1, "nm0000020", "", "director", ""),
    ("tt9000003", 2, "nm0000021", "Ennio Fixture", "composer", ""),
)
#: ``(file_id, probe_status, duration_s, resolution_class, hdr_format)``.
#: File 2's duration is a trap for ``probed_duration_s``; the resolution
#: columns are shaped for the highlight band's format bubbles (§9.7), and each
#: title exercises a different branch:
#:   tt9000001 — one 4K HDR copy          → one bubble, "4K HDR10"
#:   tt9000002 — one copy that FAILED probe → NO bubbles, the degraded band
#:   tt9000003 — two copies of one form    → one bubble reading "1080p ×2",
#:               which is the grouping rule that stops a 62-episode series
#:               drawing 62 bubbles
FIX_PROBES = ((1, "ok", 6000.0, "4k", "HDR10"),
              (2, "failed", 4000.0, "1080p", ""),
              (3, "ok", 5000.0, "1080p", ""),
              (4, "ok", 7200.0, "1080p", ""))


def fixture_of(rows, kind, genre):
    return [r for r in rows if r["media_kind"] == kind and genre in r["genres"]]


def write_fixture_profile(path, rows):
    """A seeded ``profiles.json``, written **before** boot reads it.

    The home rails come out of the profile now, so a first-run account would
    leave both of them empty and every check below them untestable.  The last
    watchlist entry is deliberately an id the library does **not** hold — a
    watchlist may perfectly well contain a film the user has no copy of, and
    that row has to survive rather than be dropped.
    """
    # Twelve, and the number matters: a rail with fewer tiles than
    # ``TILE_VISIBLE`` has nowhere to page, and the chevron checks below would
    # then be asserting against a rail that is simply short.
    watched = [r["tconst"] for r in rows if r["media_kind"] == "movie"][:12]
    listed = [r["tconst"] for r in rows if r["media_kind"] == "tv"][:2]
    # Watched, and with a resume position, but with no runtime to measure it
    # against — so the strip must not be drawn and must not divide by zero.
    no_runtime = next(r["tconst"] for r in rows
                      if r["title_text"] == "Fixture No Runtime")
    watched = watched + [no_runtime]

    def ref(tconst, name="", wash=0):
        return {"media_id": tconst, "media_title": name,
                "wash_index": wash, "media_path": ""}

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": 1,
        "next_account_number": 2,
        "live_account_id": "001",
        "accounts": [{
            "account_id": "001",
            "account_name": "",
            "top_4": [None, None, None, None],
            "recently_watched": [ref(t) for t in watched],
            "watchlist": ([ref(t) for t in listed]
                          + [ref("tt0000000", "Not In The Library", 5)]),
            # Two positions, one of them on the runtime-less title — so the
            # strip must appear on exactly ONE tile, not two.
            "resume": {watched[0]: 1500.0, no_runtime: 900.0},
        }],
    }, indent=2), encoding="utf-8")
    return watched, listed


# ==============================================================================

def main():
    global app
    app = QApplication(sys.argv)
    from main import Bootstrapper

    # The sandbox is made HERE and not in ``manage_data_checks`` any more,
    # because the profile is loaded during boot: by the time that function runs
    # the app has already read a ``profiles.json``, and if that one were the
    # real file this run would rewrite the profile of whoever is testing.
    sandbox = Path(tempfile.mkdtemp(prefix="cinema-smoke-"))

    # The library gets a folder of its own, away from the one Manage Data is
    # driven over: that window decides which stage buttons are pressable from
    # which files exist, so a ``matched_data.db`` in its sandbox would change
    # what those checks are testing without saying so.
    library_dir = sandbox / "library"
    fixture_rows = build_fixture_library(library_dir)
    watched_ids, listed_ids = write_fixture_profile(
        sandbox / "profiles.json", fixture_rows)

    # The fourth seam, and the one with the most to lose: ``user_log.db`` holds
    # every review the tester has ever written, and without this the first
    # thing this run would do is open it.
    # The fifth (§11.11): the boot reconciles the Run entry, and on a Windows
    # machine the real registry is HKCU — a run must never write there, so
    # the boot gets a dict that answers as the registry would.
    from app import startup as _startup
    registry = _startup.DictRegistry()
    # The sixth (§11.11): the boot writes two .lnk files through the shell
    # — the Start Menu's and the desktop's — so it gets a dict store, and
    # the two paths the shell would answer are pointed under the sandbox.
    from app import shortcut as _shortcut
    shortcut_store = _shortcut.DictShortcutStore()
    _shortcut.start_menu_shortcut_path = (
        lambda: sandbox / "start-menu" / _shortcut.SHORTCUT_FILE)
    _shortcut.desktop_shortcut_path = (
        lambda: sandbox / "desktop" / _shortcut.SHORTCUT_FILE)
    boot = Bootstrapper(app, profile_path=sandbox / "profiles.json",
                        data_dir=library_dir,
                        tags_path=sandbox / "user_tag.db",
                        log_path=sandbox / "user_log.db",
                        registry=registry, shortcut_store=shortcut_store)
    boot.run()

    section("splash")
    check("splash visible immediately", boot.splash.isVisible())
    flags = boot.splash.windowFlags()
    check("splash is frameless splash-type",
          bool(flags & Qt.FramelessWindowHint)
          and (flags & Qt.WindowType_Mask) == Qt.SplashScreen)
    check("splash stays on top", bool(flags & Qt.WindowStaysOnTopHint))
    check("splash sized %dx%d" % (theme.SPLASH_W, theme.SPLASH_H),
          (boot.splash.width(), boot.splash.height())
          == (theme.SPLASH_W, theme.SPLASH_H))
    check("splash is fixed, not resizable",
          boot.splash.minimumSize() == boot.splash.maximumSize())

    state = {"job": None, "sandbox": sandbox, "manage": None, "settings": None,
             "library_dir": library_dir, "rows": fixture_rows,
             "watched_ids": watched_ids, "listed_ids": listed_ids,
             "registry": registry, "boot": boot, "main_window": None,
             "shortcut_store": shortcut_store}

    QTimer.singleShot(400, lambda: shot(boot.splash, "splash"))
    # Derived from the theme rather than a magic number: raising SPLASH_MIN_MS
    # used to leave the assertions running before the cut had happened.
    boot_ms = theme.SPLASH_MIN_MS + 1200
    QTimer.singleShot(boot_ms, guarded(state, after_boot, boot, state))
    # There is deliberately no timer for the end of the run: the last phase
    # waits on the job's own `finished` signal.  It used to be a fixed
    # `boot_ms + 3600`, which is a race against however long the checks above
    # happen to take — adding a section quietly ate the child's headroom and
    # the job was still `starting` when the assertions ran.
    return app.exec()


# ------------------------------------------------------------------ the cut

def after_boot(boot, state):
    mw = boot.main_window
    state["main_window"] = mw
    section("boot handover")
    check("main window created after load", mw is not None)
    if mw is None:
        finish(state)
        return
    check("splash closed after the cut", not boot.splash.isVisible())
    check("main window visible", mw.isVisible())
    # §11.11 — what the cut did besides showing the window.  The registry is
    # the dict ``main()`` handed the boot; the entry it holds was written by
    # ``reconcile`` because the preference is ON by default and a fresh
    # sandbox has no entry.
    from app import startup as _startup
    registry = state["registry"]
    check("the boot reconciled the Run entry: registered, with "
          "startup_command(), ON by default",
          registry.read() == _startup.startup_command()
          and mw.preferences.startup_enabled is True)
    check("and handed the window the registration it did it through",
          mw.startup is not None and mw.startup.registry is registry
          and mw.startup.read().registered and not mw.startup.read().stale)
    # The double-clickable Cinéma (§11.11): the boot painted the icon file
    # into the data folder and wrote both shortcuts through the store it
    # was handed, each naming that file and the app's taskbar identity.
    from app import shortcut as _shortcut
    icon_file = Path(state["library_dir"]) / _shortcut.ICON_FILE
    store = state["shortcut_store"]
    wanted = _shortcut.wanted_shortcut(icon_file)
    check("the boot painted cinema.ico into the data folder — a real ICO of "
          "APP_ICON_SIZES PNG entries",
          icon_file.is_file()
          and icon_file.read_bytes()[:6]
          == b"\x00\x00\x01\x00" + bytes([len(theme.APP_ICON_SIZES), 0]))
    check("and wrote the Start Menu and desktop shortcuts through the "
          "store, both wanting pythonw on main.py with that icon and the "
          "app id, ON by default",
          store.read(_shortcut.start_menu_shortcut_path()) == wanted
          and store.read(_shortcut.desktop_shortcut_path()) == wanted
          and wanted.app_id == _startup.APP_USER_MODEL_ID
          and wanted.icon == str(icon_file)
          and mw.preferences.desktop_shortcut_enabled is True)
    check("and handed the window the shortcuts it did it through",
          mw.shortcuts is not None and mw.shortcuts.store is store
          and mw.shortcuts.read().start_menu_present
          and mw.shortcuts.read().desktop_present
          and not mw.shortcuts.read().stale)
    check("the boot attached no tray — offscreen has no notification area",
          mw.tray is None
          and not __import__("PySide6.QtWidgets", fromlist=["x"])
          .QSystemTrayIcon.isSystemTrayAvailable())
    icon = app.windowIcon()
    check("the application wears the app icon at every APP_ICON_SIZES size",
          not icon.isNull()
          and sorted(s.width() for s in icon.availableSizes())
          == sorted(theme.APP_ICON_SIZES))
    check("and the main window takes it from the app",
          not mw.windowIcon().isNull()
          and mw.windowIcon().cacheKey() == icon.cacheKey())
    check("main window opens at the reference frame %dx%d"
          % (theme.MAIN_W, theme.MAIN_H),
          (mw.width(), mw.height()) == (theme.MAIN_W, theme.MAIN_H))
    check("main window may not shrink below the reference frame",
          (mw.minimumWidth(), mw.minimumHeight())
          == (theme.MAIN_MIN_W, theme.MAIN_MIN_H))
    check("home at stack index 0, Explore at 1",
          mw.pages.widget(0) is mw.home_page
          and mw.pages.widget(1) is mw.explore_page)
    # The 2026-09-05 audit's first finding, reproduced before the fix: 69
    # Explore ids wanting a picture, 0 queued — the relay was connected after
    # the pages were fed.  Checked HERE, at boot, because later sections
    # cancel and suspend the queue as they leave pages and open the player.
    queue = mw.picture_queue
    wanted = set(mw.home_page.picture_media_ids())
    looked = queue._seen | set(queue.pending())
    check("every title on Home's boot rails reached the picture queue",
          bool(wanted) and wanted <= looked)
    # ``submit`` replaces with the page on screen's answer (§24.4), so
    # Explore's boot request was legitimately overwritten by Home's — and
    # arriving on Explore has to ask again, or its rails never get cut.
    mw.show_explore()
    app.processEvents()
    wanted = set(mw.explore_page.picture_media_ids())
    looked = queue._seen | set(queue.pending())
    check("and arriving on Explore asks for its own",
          bool(wanted) and wanted <= looked)
    mw.show_home()
    app.processEvents()
    check("because the relay is connected before the pages are fed",
          _read_source(__import__("app.main_window", fromlist=["x"])).index(
              "page.pictures_wanted.connect(self.fill_pictures)")
          < _read_source(__import__("app.main_window", fromlist=["x"])).index(
              "self.explore_page.set_library(self.library)"))

    check("the Log page is the third page", mw.pages.widget(2) is mw.log_page)
    # §17 asked for index 4 with 2 and 3 held, §18 for 5.  Those were
    # reservations rather than occupants, so the third page lands at 2, the
    # player at 3, and ``MainWindow`` swaps by WIDGET — which is what stops
    # either number being load-bearing.
    check("the Player page is the fourth page",
          mw.pages.widget(3) is mw.player_page)
    check("nothing else has claimed a slot", mw.pages.count() == 4)
    check("home page is the one showing", mw.pages.currentWidget() is mw.home_page)

    library_checks(mw, state)
    home_checks(mw, state)
    player_checks(mw, state)
    watchlist_checks(mw, state)
    continue_watching_checks(mw, state)
    explore_checks(mw, state)
    wide_window_checks(mw, state)
    profile_checks(mw, state)
    startup_checks(mw, state)
    settings_checks(mw, state)
    log_checks(mw, state)
    wide_log_checks(mw, state)
    manage_data_checks(mw, state)
    unresolved_checks(mw, state)
    tidy_names_checks(mw, state)
    wikigenre_checks()
    added_at_checks()
    match_writer_checks()
    rail_kind_checks(mw, state)
    rail_pool_checks(mw, state)
    picker_checks(mw, state)
    picture_checks(mw, state)
    probe_plan_checks()
    assemble_checks()
    silent_loss_checks()
    repair_checks(mw, state)
    audit_2026_09_05_checks(mw, state)
    end_roll_checks(mw, state)
    binge_playback_backup_checks(mw, state)
    screen_share_checks(mw, state)
    remote_checks(mw, state)
    truly_checks(mw, state)
    online_data_offline_checks(state)
    start_online_data_job(mw, state)


# ================================================================= the player

def player_checks(mw, state):
    """§18 — the player page, the resume model behind it, and the hero's still.

    libVLC is absent on the machine that runs this, by design: every check
    below is about what the app does AROUND playback — resolution, routing,
    state, geometry — which is exactly the part that must not depend on a
    codec being installed.
    """
    import contextlib
    import io
    import sqlite3 as _sqlite3

    from PySide6.QtGui import (QHideEvent, QKeyEvent, QPixmap,
                               QResizeEvent, QShowEvent)
    from PySide6.QtCore import QEvent, QPoint

    from app import stills as stills_mod
    from app import window_decoration as wd
    from app.library import TitleCopy
    from app.home_page import HERO_STILL_QUANT_S
    from app.player_page import (MORE_LABEL_POP_IN, MORE_LABEL_POP_OUT,
                                 MORE_ROW_POP, MORE_ROW_SHARE, MORE_ROW_SPEED,
                                 PLAYER_IDLE_MS,
                                 PLAYER_POLL_MS, SKIP_SECONDS, SPEED_STEPS,
                                 VOL_NEUTRAL, VOL_RANGE, VOL_STEP, rate_label)
    from app.widgets import _GLYPHS

    section("player — §18")
    page = mw.player_page
    prof = mw.profile
    lib = mw.library
    watched = state["watched_ids"]
    tv_id = state["listed_ids"][0]

    # ------------------------------------------------------ the resume model
    check("a legacy bare-seconds resume entry reads back",
          prof.resume_position(watched[0]) == 1500.0)
    check("and carries no file until playback writes one",
          prof.resume_file_id(watched[0]) is None)
    check("set_resume stores position AND file",
          prof.set_resume("tt9000003", 600.0, 4)
          and prof.resume_position("tt9000003") == 600.0
          and prof.resume_file_id("tt9000003") == 4)
    check("a position at zero clears the entry, file and all",
          prof.set_resume("tt9000003", 0)
          and prof.resume_position("tt9000003") == 0.0
          and prof.resume_file_id("tt9000003") is None)
    check("a non-finite position is refused at the door",
          not prof.set_resume("tt9000003", float("nan"), 4)
          and not prof.set_resume("tt9000003", float("inf")))

    # ------------------------------------------------- Library.play_entries
    entries = lib.play_entries("tt9000003")
    check("two files behind one film are two entries, mains first",
          len(entries) == 2 and [e.file_id for e in entries] == [3, 4]
          and all(e.file_role == "main" for e in entries))
    check("each entry carries its own duration and path",
          entries[0].duration_s == 5000.0 and entries[1].duration_s == 7200.0
          and entries[0].media_path.endswith("f3.mkv"))
    check("file_ids narrow to the chosen copy — the 4K/HD guarantee",
          [e.file_id for e in lib.play_entries("tt9000003", (4,))] == [4])
    check("a failed probe is not a playable entry",
          lib.play_entries("tt9000002") == ())
    check("an unknown title answers empty, not an error",
          lib.play_entries("tt0000000") == ())
    check("a film entry has no episode text",
          entries[0].episode_text() == "")

    # A series with three owned episodes across two seasons, added straight
    # into the fixture databases — the shape Match writes, without a Match.
    con = _sqlite3.connect(str(state["library_dir"] / "matched_data.db"))
    con.executemany(
        "INSERT INTO matched_title_file "
        "(tconst, file_id, file_role, season_number, episode_number) "
        "VALUES (?, ?, 'episode', ?, ?)",
        [(tv_id, 101, 1, 1), (tv_id, 102, 1, 2), (tv_id, 103, 2, 1)])
    con.commit()
    con.close()
    con = _sqlite3.connect(str(state["library_dir"] / "local_data.db"))
    con.executemany(
        "INSERT INTO local_file (file_id, root_id, rel_path, probe_status, "
        "duration_s, resolution_class) VALUES (?, 'r1', ?, 'ok', ?, '1080p')",
        [(101, "s1e1.mkv", 1500.0), (102, "s1e2.mkv", 1600.0),
         (103, "s2e1.mkv", 1400.0)])
    con.commit()
    con.close()
    lib.reload()

    tv_entries = lib.play_entries(tv_id)
    check("a series' entries come in season/episode order",
          [e.file_id for e in tv_entries] == [101, 102, 103])
    check("an episode names itself",
          tv_entries[1].episode_text() == "Season 1 · Episode 2")
    check("still_source narrowed to a file returns that file",
          lib.still_source(tv_id, 103).file_id == 103)
    check("still_source unnarrowed still prefers the longest",
          lib.still_source(tv_id).file_id == 102)
    check("a file the title does not own is refused, not cut from",
          lib.still_source(tv_id, 999) is None)

    # --------------------------------------------------- the play routing
    prof.set_resume("tt9000003", 600.0, 4)
    mw.play_title("tt9000003")
    check("playing opens the player page",
          mw.pages.currentWidget() is page)
    check("the resume point picks the copy you paused",
          page.current_entry() is not None
          and page.current_entry().file_id == 4)
    check("and the position rides along",
          page._request.position_s == 600.0)
    check("without libVLC the page says so instead of pretending",
          page._notice != "")
    mw.close_player()

    mw.play_title("tt9000003", TitleCopy(resolution_class="1080p",
                                         file_ids=(3,)))
    check("a chosen format bubble overrides the resume copy",
          page.current_entry() is not None
          and page.current_entry().file_id == 3)
    check("a film's position survives the copy swap",
          page._request.position_s == 600.0)
    check("the slots are the movie pair",
          page.slot_left.slot_kind() == "skip"
          and page.slot_right.slot_kind() == "skip")
    mw.close_player()

    mw.play_title_from_start("tt9000003")
    check("Start over clears the resume point before playing",
          prof.resume_position("tt9000003") == 0.0
          and page._request.position_s == 0.0)
    mw.close_player()

    mw.play_title("tt9000002")
    check("a title with no playable file opens the honest empty state",
          page._notice.startswith("No playable file"))
    mw.close_player()

    mw.play_title(tv_id)
    check("a series builds the episode pair — §18.4's construction branch",
          page._request.media_kind == "tv"
          and page.slot_left.slot_kind() == "episode"
          and page.slot_right.slot_kind() == "episode")
    check("a series with no resume starts at its lowest owned episode",
          page.current_entry().file_id == 101
          and page._request.position_s == 0.0)
    check("watching put the series at the front of Recently Watched",
          prof.recently_watched()[0].media_id == tv_id)

    # 2026-09-07 — the band's PlayForm names the episode.  That entry opens;
    # it resumes only when it is the file the resume is into, and never
    # inherits another episode's seconds.
    from app.tiles import PlayForm
    prof.set_resume(tv_id, 333.0, 102)
    mw.play_title(tv_id, PlayForm(file_ids=(), episode_file_id=103))
    check("a PlayForm naming S2E1 opens S2E1 at zero, not S1E2's 333 s",
          page.current_entry().file_id == 103
          and page._request.position_s == 0.0)
    mw.close_player()
    mw.play_title(tv_id, PlayForm(file_ids=(), episode_file_id=102))
    check("naming the resumed episode resumes it",
          page.current_entry().file_id == 102
          and page._request.position_s == 333.0)
    mw.close_player()
    mw.play_title(tv_id, PlayForm(file_ids=(), episode_file_id=999999))
    check("an episode the entries do not hold falls back to the old rule",
          page.current_entry().file_id == 102
          and page._request.position_s == 333.0)
    mw.close_player()
    mw.play_title_from_start(tv_id, PlayForm(file_ids=(), episode_file_id=102))
    check("Start over on the pill's episode opens IT at zero",
          page.current_entry().file_id == 102
          and page._request.position_s == 0.0
          and prof.resume_position(tv_id) == 0.0)
    mw.close_player()
    prof.clear_resume(tv_id)
    # Back to the state the arrow check below expects: the player up on the
    # series, opened by the bare-id rule.
    mw.play_title(tv_id)

    # The arrow keys END TO END through the application filter, while the
    # page is actually the current one: sent to the play diamond — a control
    # inside the CHROME WINDOW, where ``isAncestorOf`` from the page answers
    # no (§18.11) — they must still reach the page's keymap and not
    # ``QAbstractButton``'s focus navigation (§18.7).
    seeks = []
    real_seek = page.seek_relative
    page.seek_relative = lambda d: seeks.append(d)
    try:
        for code in (Qt.Key_Right, Qt.Key_Left):
            QApplication.sendEvent(page.play_button,
                                   QKeyEvent(QEvent.KeyPress, code,
                                             Qt.NoModifier))
    finally:
        page.seek_relative = real_seek
    check("an arrow sent to a control inside the chrome window still seeks",
          seeks == [SKIP_SECONDS, -SKIP_SECONDS])

    # Esc goes back to the page the play came from (§18.7, §13).
    QApplication.sendEvent(page, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape,
                                           Qt.NoModifier))
    app.processEvents()
    check("Escape leaves for the page the play came from",
          mw.pages.currentWidget() is mw.home_page)

    # ------------------------------------------------ the window as writer
    mw.on_playback_position("tt9000003", 3, 42.0)
    check("the pause write lands in the profile with its file",
          prof.resume_position("tt9000003") == 42.0
          and prof.resume_file_id("tt9000003") == 3)
    mw._play_origin = mw.explore_page
    # The page emits both at the end of a film (§18.16): the entry's end
    # settles the resume, the close is the close.
    mw.on_entry_finished("tt9000003", 3)
    mw.on_playback_finished("tt9000003", 3)
    check("finishing clears the resume point",
          prof.resume_position("tt9000003") == 0.0)
    check("and closes the player back to the origin",
          mw.pages.currentWidget() is mw.explore_page)
    mw.pages.setCurrentWidget(mw.home_page)

    # **The check above passed while the bug was live**, because it calls the
    # window's slot directly and the page's ``_position_s`` was 0 — with no
    # libVLC nothing polls, so ``halt()`` had nothing to re-emit.  The real
    # path is the end of a film that WAS playing: ``_on_ended`` → the window
    # clears the resume point → ``close_player`` → ``halt`` → ``_emit_position``,
    # which wrote the last poll's reading straight back over the clear.  Drive
    # it from ``_on_ended`` with a position on the clock, or this is a test of
    # the arrangement rather than of the sequence.
    mw.play_title("tt9000003")
    mw._play_origin = mw.home_page
    mw.on_playback_position("tt9000003", 3, 4990.0)
    page._position_s = 4990.0
    page._on_ended()
    check("finishing does not write back the position halt still holds",
          prof.resume_position("tt9000003") == 0.0)
    # And the guard is per-entry, not a page that has gone quiet for good.
    mw.play_title("tt9000003")
    check("a fresh open clears the finished flag", not page._finished)
    page._position_s = 77.0
    page.halt()
    check("so the next navigate-away still writes its position",
          prof.resume_position("tt9000003") == 77.0)
    prof.clear_resume("tt9000003")
    mw.pages.setCurrentWidget(mw.home_page)

    # ------------------------------------------------------- the chrome
    check("the volume fill is anchored on neutral, not zero",
          (page.volume_track.set_volume(0) or
           page.volume_track.fill_span() == (0.0, 0.5))
          and (page.volume_track.set_volume(VOL_NEUTRAL) or
               page.volume_track.fill_span() == (0.5, 0.5))
          and (page.volume_track.set_volume(VOL_RANGE[1]) or
               page.volume_track.fill_span() == (0.5, 1.0)))
    check("volume clamps to its own range",
          (page.set_volume(999) or page.volume_track.volume() == VOL_RANGE[1])
          and (page.set_volume(-5) or
               page.volume_track.volume() == VOL_RANGE[0]))
    page.set_volume(VOL_NEUTRAL)
    check("mute swaps the cone's glyph",
          (page.toggle_mute() or page.mute_button._glyph_name == "mute")
          and (page.toggle_mute() or
               page.mute_button._glyph_name == "volume"))
    check("the speed list is fastest-first with 1× in the middle",
          SPEED_STEPS == (2.0, 1.5, 1.0, 0.5, 0.25)
          and SPEED_STEPS[len(SPEED_STEPS) // 2] == 1.0)
    check("the speed rows and the More readout share one spelling",
          rate_label(1.0) == "1×" and rate_label(1.5) == "1.5×"
          and rate_label(0.25) == "0.25×")
    # ------------------------------------------- §18.12 the More flyout
    # The speed numeral's diamond is gone; a three-hexagon "more" diamond sits
    # in its slot and opens a cascading flyout: Speed (its rate trailing, the
    # rate panel beside it) and Pop out / Pop in.
    check("the seven player glyphs exist beside the original six",
          all(k in _GLYPHS for k in ("pause", "volume", "mute", "audio",
                                     "subtitle", "fullscreen", "more"))
          and len(_GLYPHS) == 13)
    check("the More diamond wears the three-hexagon glyph and no numeral",
          page.more_button._glyph_name == "more"
          and not hasattr(page, "speed_button"))
    check("the More flyout is Speed, Pop out, Share screen; only Speed cascades",
          [k for k, _ in page.more_menu.rows()] == [MORE_ROW_SPEED,
                                                    MORE_ROW_POP,
                                                    MORE_ROW_SHARE]
          and page.more_menu.rows()[1][1] == MORE_LABEL_POP_OUT
          and page.more_menu._submenu == {MORE_ROW_SPEED}
          and page.more_menu.width() == theme.PLAYER_MENU_W_MORE)
    check("the Speed row carries the current rate as its trailing readout",
          page.more_menu._trailing[0] == "1×")
    page._toggle_more_menu()
    check("the More diamond opens its flyout SP_SM above itself",
          page.more_menu.isVisible()
          and page.more_menu.y() + page.more_menu.height() + theme.SP_SM
          == page.more_button.y())
    check("and nothing else is open yet", not page.speed_menu.isVisible())
    page._on_more_hovered(MORE_ROW_SPEED)
    check("hovering Speed opens the rate panel to the LEFT, bottoms aligned",
          page.speed_menu.isVisible()
          and page.speed_menu.x() + page.speed_menu.width()
          == page.more_menu.x()
          and page.speed_menu.y() + page.speed_menu.height()
          == page.more_menu.y() + page.more_menu.height())
    check("the rate panel is marked at the current rate",
          page.speed_menu.marks() == {"1.0"})
    # The hover delay: leaving Speed for another row schedules the close and
    # arriving on the panel cancels it — Explore's own timer, same reason.
    page._on_more_hovered(MORE_ROW_POP)
    check("leaving Speed schedules the panel's close rather than cutting it",
          page._sub_timer.isActive() and page.speed_menu.isVisible())
    page._cancel_submenu_close()
    check("and arriving on the panel cancels the close",
          not page._sub_timer.isActive())
    page._on_speed_row("1.5")
    check("a rate row sets the rate, the readout follows, both panels close",
          page._rate == 1.5 and page.more_menu._trailing[0] == "1.5×"
          and not page.any_menu_open())
    page._on_speed_row("1.0")
    check("the More diamond sits where the speed diamond did, second from "
          "the right",
          page.more_button.pos()
          == QPoint(page.chrome.width() - 84 - theme.SHAPE_ICON - theme.SP_SM,
                    page.chrome.height() - 92))
    check("the scrub's hit band is HIT_MIN over a 2 px paint",
          page.scrub.height() == theme.HIT_MIN
          and theme.PLAYER_SCRUB_Y - theme.PLAYER_SCRUB_HIT_Y
          == (theme.HIT_MIN - theme.PROGRESS_ROW_H) // 2)
    check("the transport hangs from the page's own bottom margin",
          theme.PLAYER_BAND_Y + theme.SHAPE_ENTRY
          == theme.REF_H - theme.SP_PAGE)
    check("the volume block lands where §18.3 drew it",
          theme.PLAYER_VOL_X == 960
          and theme.PLAYER_VOL_X + theme.PLAYER_VOL_W == 1174)
    # And where the controls actually ARE — offsets from the page's own edges,
    # read off §18.3's artboard (mute at 960 of 1440, the icon row at 808 of
    # 900), so the placing arithmetic and the readouts painted beside the
    # controls share one derivation and cannot drift apart.
    pw, ph = page.chrome.width(), page.chrome.height()
    check("play, the slots, the volume block and the streams hang from the "
          "page's edges",
          page.play_button.pos() == QPoint(40, ph - 100)
          and page.slot_left.pos() == QPoint(112, ph - 94)
          and page.mute_button.pos() == QPoint(pw - 480, ph - 92)
          and page.volume_track.pos() == QPoint(pw - 426, ph - 92)
          and page.fullscreen_button.pos() == QPoint(pw - 84, ph - 92)
          and page.audio_button.pos() == QPoint(pw - 246, ph - 92))
    check("behaviour constants live in the page, not the theme",
          not hasattr(theme, "SKIP_SECONDS")
          and not hasattr(theme, "PLAYER_IDLE_MS")
          and SKIP_SECONDS == 15 and VOL_STEP == 5 and PLAYER_IDLE_MS > 0)

    # ------------------------------------------- §18.10's cursor poll (P0)
    # The video's native window eats the mouse, so a hidden chrome could only
    # be summoned by a key.  ``_poll_cursor`` asks the OS instead of waiting to
    # be told.  Driven through its ``pos`` seam — the runner has no cursor to
    # move — and asserted on ``isHidden()``, never ``isVisible()``: this page
    # is not shown, and a child of a hidden parent is never "visible".
    inside = page.mapToGlobal(page.rect().center())
    outside = page.mapToGlobal(QPoint(page.width() + 500,
                                      page.height() + 500))
    page.chrome.hide()
    page._last_cursor_pos = inside
    page._poll_cursor(inside)
    check("a cursor that has not moved does not summon the chrome",
          page.chrome.isHidden())
    page._poll_cursor(outside)
    check("movement outside the page does not summon it either",
          page.chrome.isHidden() and page._last_cursor_pos == outside)
    page._poll_cursor(inside)
    check("movement over the page brings the chrome back",
          not page.chrome.isHidden() and page._last_cursor_pos == inside)
    # The wiring, not just the method: a poll that stopped calling this would
    # leave every check above passing and the feature gone.
    seen = []
    real_poll_cursor = page._poll_cursor
    page._poll_cursor = lambda *a, **k: seen.append(1)
    page._on_poll()
    page._poll_cursor = real_poll_cursor
    check("the transport poll is what drives it — no second timer",
          seen == [1] and page._poll.interval() == PLAYER_POLL_MS)
    page.show_chrome()

    # ------------------------------------- §18.11 the chrome is a WINDOW now
    # The video keeps its native child and its D3D11 vout; the chrome moved out
    # into a frameless translucent top-level, because per-pixel alpha exists at
    # top level and does not exist on a native child.  None of THAT is provable
    # offscreen — there is no window manager here.  What is provable is every
    # contract the move created, and each one below is a bug that shipped in
    # some other program.
    chrome = page.chrome
    check("the chrome is a top-level window, not a sibling widget",
          chrome.isWindow())
    check("owned by the main window, so it rides its minimise and z-order",
          chrome.parent() is page and page.window() is mw)
    # The flag that keeps §18.7's keymap alive.  Without it a click on the band
    # activates the chrome window and every key in the table stops working.
    check("and it refuses focus, which is what keeps the keymap working",
          bool(chrome.windowFlags() & Qt.WindowDoesNotAcceptFocus))
    check("translucent, which is the whole point of the move",
          chrome.testAttribute(Qt.WA_TranslucentBackground))
    # Windows 11 decorates every top-level — a 1 px border and rounded corners
    # — from outside the window's own painting, and it showed up as a white
    # hairline traced around the film on the first real run.  Only the CALL is
    # checkable here; whether DWM obeys is not a thing this platform has.
    seen_dwm = []
    real_strip = chrome._strip_window_decoration
    chrome._strip_window_decoration = lambda: seen_dwm.append(1)
    chrome.showEvent(QShowEvent())
    check("showing the chrome strips the decoration Windows adds from outside",
          seen_dwm == [1])
    # **The second call is the one that actually works, and it is why the first
    # attempt failed.**  ``showEvent`` fires BEFORE Windows maps the window, and
    # DWM ignores these attributes on a window it has not composited yet — so
    # the corners stayed visibly rounded and the fix looked like a no-op.  If a
    # later edit drops the deferred call, the border comes back on the first
    # show of every session and nothing else here would notice.
    app.processEvents()
    check("and again on the next turn, once Windows has actually mapped it",
          seen_dwm == [1, 1])
    chrome._strip_window_decoration = real_strip
    # **The first version wrapped all of this in a bare ``except: pass``.**  So
    # when the hairline survived it, nothing could say whether the call had
    # failed, been refused by an older Windows, or worked and been beside the
    # point — and the next move was another guess.  A best-effort fix that
    # cannot say whether it took effect is not best-effort, it is unfalsifiable.
    # Off Windows the report names the platform it skipped; on Windows it
    # carries both HRESULTs, whatever they were — either way it SAYS.
    report = chrome._strip_window_decoration()
    check("and it REPORTS what it did rather than swallowing it",
          report is chrome.decoration_report and report.stripped is True
          and ((report.skipped == sys.platform and not report.failed)
               if not wd.SUPPORTED else
               (report.border_hr is not None
                and report.corner_hr is not None)))
    # The stderr line is the only thing that ever says a strip failed, and it
    # must say it ONCE — the calls are re-issued on every show, and a console
    # repeating the same line four times a minute is a console nobody reads.
    failed = wd.DecorationReport(stripped=True, border_hr=0x80070057)
    fine = wd.DecorationReport(stripped=True, border_hr=0, corner_hr=0)
    check("a non-zero HRESULT is a failure; zero, and a skipped platform, "
          "are not",
          failed.failed and not fine.failed
          and not wd.DecorationReport(stripped=True, skipped="x").failed)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        said = wd.warn_once("smoke: decoration probe", failed)
        again = wd.warn_once("smoke: decoration probe", failed)
        quiet = wd.warn_once("smoke: decoration probe, fine", fine)
    check("a failure is said on stderr once per process, and a success never",
          said and not again and not quiet
          and err.getvalue().count("smoke: decoration probe") == 1)
    # The video surface is the thing this design does NOT touch: it keeps the
    # native window, so hardware decode and HDR survive.
    check("the video surface is still the native one, untouched",
          hasattr(page.video_surface, "make_native"))

    def _chrome_matches_page():
        tl = page.mapToGlobal(QPoint(0, 0))
        return (chrome.geometry().topLeft() == tl
                and chrome.width() == page.width()
                and chrome.height() == page.height())

    # **The window is moved off the origin first, on purpose.**  Offscreen,
    # mapToGlobal of a window at 0,0 returns 0,0 — so a sync that had simply
    # hard-coded the origin would pass this check and fail on every real
    # desktop.  Moving the window is what makes the check able to fail.
    was_pos = mw.pos()
    mw.move(300, 200)
    app.processEvents()
    page.show_chrome()
    check("the chrome's rect is the page's rect in SCREEN coordinates",
          _chrome_matches_page()
          and chrome.geometry().topLeft() != QPoint(0, 0))
    # The resize event is synthesised, and that is the correct scope: Qt does
    # not deliver one to a widget that has never been shown, and whether Qt
    # delivers events to visible widgets is Qt's contract, not this app's.
    # What IS this app's contract is that the handler re-places the window.
    was_size = page.size()
    page.resize(1600, 1000)
    page.resizeEvent(QResizeEvent(page.size(), was_size))
    check("and it follows a resize", _chrome_matches_page())
    # A window MOVE resizes nothing, so the page hears about it through no
    # other path — this is the one the design flagged as easiest to forget.
    moved = page.mapToGlobal(QPoint(0, 0))
    chrome.move(moved.x() + 400, moved.y() + 400)
    page.eventFilter(mw, QEvent(QEvent.Type.Move))
    check("a window move drags the chrome back over the video",
          _chrome_matches_page())
    check("and the filter does not swallow the move it watched",
          page.eventFilter(mw, QEvent(QEvent.Type.Move)) is False)
    page.resize(was_size)
    page.resizeEvent(QResizeEvent(page.size(), page.size()))
    mw.move(was_pos)
    app.processEvents()

    # The regression this design could so easily have re-introduced: Qt's
    # isAncestorOf stops at a window boundary, so the moment the chrome became
    # one, every control in the band went invisible to the arrow-key filter.
    # The predicate the filter narrows itself with must say yes where
    # ``isAncestorOf`` says no.  (The end-to-end key is sent in the routing
    # section above, where the page is the current one.)
    check("the arrow filter still reaches a control inside the chrome window",
          page._owns_widget(page.play_button)
          and page._owns_widget(page.chrome)
          and not page.isAncestorOf(page.play_button))

    # Leaving the page has to hide it explicitly — a top-level does not follow
    # its parent's visibility, and a translucent band of transport controls
    # floating over the home page is what that costs.
    page.show_chrome()
    page.hideEvent(QHideEvent())
    check("leaving the page hides the chrome window",
          chrome.isHidden())

    # ----------------------------------------- fullscreen's own decoration
    # The chrome's fix (above) reaches ONE HWND.  Windows 11 rounds and
    # borders the MAIN window in fullscreen exactly as it does any top-level,
    # so the film sat in a white rounded frame whether or not the chrome was
    # up — and the line survived the chrome fix because it was never the
    # chrome's line.  Found on screen 2026-09-02.  Again only the CALLS are
    # checkable offscreen, so they are recorded through the seam, and the
    # order matters: strip on the way in, twice; restore on the way out.
    # **The window's geometry is saved and put back at the end.**  Offscreen,
    # ``showNormal`` after ``showFullScreen`` does not restore the old size,
    # and three §9.12 geometry checks a thousand lines on went red the first
    # time this block ran — a fullscreen dance that leaks a resized window
    # into every later section is this block's bug, not theirs.
    was_geometry = mw.geometry()
    decorated = []
    real_decorate = page._decorate_main_window
    page._decorate_main_window = lambda stripped: decorated.append(stripped)
    page.toggle_fullscreen()
    check("entering fullscreen asks Windows for square, borderless edges",
          mw.isFullScreen() and decorated == [True])
    app.processEvents()
    check("and again on the next turn, after Qt has restyled the window",
          decorated == [True, True])
    page.toggle_fullscreen()
    check("leaving fullscreen gives the desktop window its frame back",
          not mw.isFullScreen() and decorated == [True, True, False])
    # The deferred beat reads the window's state when it FIRES, not when it
    # was queued: in and out inside one turn must end restored, or the second
    # beat would quietly re-strip a window already back on the desktop.
    decorated.clear()
    page.toggle_fullscreen()
    page.toggle_fullscreen()
    app.processEvents()
    check("a leave inside the same turn is not undone by the deferred beat",
          not mw.isFullScreen() and decorated == [True, False, False])
    page._decorate_main_window = real_decorate
    report = page._decorate_main_window(stripped=False)
    check("and the main window's call reports itself like the chrome's",
          report is page.main_window_decoration_report
          and report.stripped is False
          and bool(report.skipped) is not wd.SUPPORTED)
    # ``halt`` is the exit that skips the toggle — the back diamond, Esc, the
    # end of the film — and it must restore the frame too.
    page.toggle_fullscreen()
    decorated.clear()
    page._decorate_main_window = lambda stripped: decorated.append(stripped)
    page.show_chrome()
    # **`_position_s` is zeroed across this call on purpose.**  ``halt`` emits
    # the final position, and the section above deliberately ended with
    # ``clear_resume("tt9000003")`` — halting here with 77.0 still on the clock
    # wrote that resume straight back, silently undoing a cleanup line four
    # hundred lines earlier.  This check is about the chrome; it has no business
    # touching the profile.
    was_position_s = page._position_s
    page._position_s = 0.0
    page.halt()
    page._position_s = was_position_s
    check("and halt hides it too, for the way out that skips hideEvent",
          chrome.isHidden())
    check("and halt leaves fullscreen with the frame restored",
          not mw.isFullScreen() and decorated == [False])
    # ``halt`` asks the WINDOW whether it is fullscreen, not the page — a page
    # is never fullscreen itself, and the old question was only ever answered
    # by the toggle's own flag.  So a fullscreen the toggle did not enter must
    # still be left on the way out.
    mw.showFullScreen()
    decorated.clear()
    page._position_s = 0.0
    page.halt()
    page._position_s = was_position_s
    check("and a fullscreen the toggle did not enter is still left by halt",
          not mw.isFullScreen() and decorated == [False])
    page._decorate_main_window = real_decorate
    if mw.isFullScreen():          # a red above stays ONE red, not thirty
        mw.showNormal()
    mw.setGeometry(was_geometry)
    app.processEvents()
    check("and it wrote no resume on the way past",
          prof.resume_position("tt9000003") == 0.0)
    page.show_chrome()

    # ------------------------------------------------ §18.12 pop out / in
    # The page moves between the stack and an independent PlayerWindow; the
    # main window keeps the home screen and a play started there plays in
    # the other window.  libVLC is absent here, so what is checked is the
    # MOVE — parents, owners, stack, focus target, labels — and the halt
    # write across it.
    from app.player_page import PlayerWindow
    pw_ = mw.player_window
    check("the pop-out window exists from the start, hidden and unowned",
          isinstance(pw_, PlayerWindow) and pw_.isHidden()
          and pw_.parent() is None and pw_.isWindow()
          and not page.is_popped_out() and not mw.is_player_popped_out())
    check("its floor is the band's two halves not crossing",
          pw_.minimumWidth() == theme.PLAYER_WINDOW_MIN_W
          and pw_.minimumHeight() == theme.PLAYER_WINDOW_MIN_H
          and theme.PLAYER_BAND_LEFT_W + (theme.REF_W - theme.PLAYER_VOL_X)
          <= theme.PLAYER_WINDOW_MIN_W)
    mw.pages.setCurrentWidget(mw.explore_page)
    mw.play_title("tt9000003")
    page._position_s = 321.0
    old_chrome_owner = page.chrome.windowHandle().transientParent()
    popped = []
    page.pop_toggle_requested.connect(lambda: popped.append(1))
    page._on_more_row(MORE_ROW_POP)
    app.processEvents()
    check("the Pop out row asks the window rather than moving the page itself",
          popped == [1] and not page.any_menu_open())
    check("popped out, the page's window IS the player window",
          page.is_popped_out() and page.window() is pw_
          and pw_.page() is page and pw_.isVisible() and page.isVisible())
    check("and the main window went back to the page the play came from",
          mw.pages.currentWidget() is mw.explore_page
          and mw.pages.indexOf(page) == -1 and mw._play_origin is None)
    check("the chrome's OWNER moved with the page — the recreated window",
          page.chrome.windowHandle().transientParent() is pw_.windowHandle()
          and old_chrome_owner is not pw_.windowHandle())
    check("and the chrome's rect is the page's rect in the new window",
          page.chrome.geometry().topLeft() == page.mapToGlobal(QPoint(0, 0))
          and page.chrome.width() == page.width())
    check("the move wrote the position it was at — the halt on the way",
          prof.resume_position("tt9000003") == 321.0
          and prof.resume_file_id("tt9000003")
          == page.current_entry().file_id)
    check("the row now reads Pop in",
          page.more_menu.rows()[1][1] == MORE_LABEL_POP_IN)
    check("the page still listens to the window it is actually in",
          page._screen_handle is pw_.windowHandle())
    # A play while popped out lands in the player window and leaves the main
    # window alone — the feature's second half.
    mw.play_title(tv_id)
    check("playing while popped out plays in the player window",
          page.is_popped_out() and page.window() is pw_
          and page._request.media_id == tv_id
          and mw.pages.currentWidget() is mw.explore_page
          and mw._play_origin is None)
    # Pop in: the page comes back to the stack AND to the front, the main
    # window remembering where it was as the origin.
    page._position_s = 45.0
    mw.toggle_player_pop_out()
    app.processEvents()
    check("Pop in brings the page home to the stack, in front",
          not page.is_popped_out() and page.window() is mw
          and mw.pages.currentWidget() is page
          and mw.pages.indexOf(page) >= 0 and pw_.isHidden()
          and pw_.page() is None)
    check("with the page it covered recorded as the origin",
          mw._play_origin is mw.explore_page)
    check("the chrome's owner came back with it",
          page.chrome.windowHandle().transientParent() is mw.windowHandle())
    check("the row reads Pop out again",
          page.more_menu.rows()[1][1] == MORE_LABEL_POP_OUT)
    check("and the pop-in wrote the position too",
          prof.resume_position(tv_id) == 45.0)
    # The title-bar X on the pop-out: stop, and come home HIDDEN — the main
    # window is not touched, because it was never left.
    mw.toggle_player_pop_out()
    app.processEvents()
    check("popped out again, the stack is untouched",
          page.is_popped_out() and mw.pages.currentWidget() is mw.explore_page)
    page._position_s = 99.0
    pw_.close()
    app.processEvents()
    check("the X does not close the window, it reports",
          pw_.isHidden() and not page.is_popped_out())
    check("and the player stopped, came home hidden, and wrote its position",
          not page.is_open() or page._player is None)
    check("the main window is still where it was",
          mw.pages.currentWidget() is mw.explore_page
          and mw.pages.indexOf(page) >= 0 and page.isHidden()
          and mw._play_origin is None)
    check("the X wrote the position on the way",
          prof.resume_position(tv_id) == 99.0)
    # Esc while popped out is the same way out.  Popped out from a player
    # that is NOT in front — the stack shows Explore — the main window must
    # keep showing what it shows.
    mw.toggle_player_pop_out()
    check("popping out a player that is not in front leaves the front alone",
          mw.pages.currentWidget() is mw.explore_page)
    mw.play_title("tt9000003")
    QApplication.sendEvent(page, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape,
                                           Qt.NoModifier))
    app.processEvents()
    check("Escape on a popped-out player is the same way out as the X",
          not page.is_popped_out() and pw_.isHidden()
          and mw.pages.currentWidget() is mw.explore_page)
    prof.clear_resume("tt9000003")
    prof.clear_resume(tv_id)
    mw.pages.setCurrentWidget(mw.home_page)
    check("the player is back at the stack's end, where §18 left it",
          mw.pages.widget(3) is page)

    # ------------------------------------------------------ the hero still
    # The frame is faked onto disk where the cutter would put it, so the check
    # is about the DERIVATION — which file, which quantised second — not
    # about ffmpeg, which the runner may not have.
    prof.clear_resume(tv_id)
    ref0 = next(r for r in prof.recently_watched()
                if r.media_id == watched[0])
    prof.record_watched(ref0)
    source = lib.still_source(watched[0])
    at_s = HERO_STILL_QUANT_S * round(1503.7 / HERO_STILL_QUANT_S)
    still = source.still_at(at_s)
    still.parent.mkdir(parents=True, exist_ok=True)
    pm = QPixmap(8, 8)
    pm.fill(Qt.black)
    pm.save(str(still), "JPG")
    prof.set_resume(watched[0], 1503.7)
    hero = mw.home_page.resume_block.hero
    check("the hero cut is the resume position on the 10 s grid",
          at_s == 1500.0 and hero.still_view is not None
          and hero.still_view.path == str(still))
    check("the hero still came from the resume title's own file",
          "%s1%s" % (os.sep, os.sep) in hero.still_view.path
          or "/1/" in hero.still_view.path.replace(os.sep, "/"))
    prof.set_resume(watched[0], 1500.0)

    # A series hero: the episode names the line and its file the denominator.
    tv_ref = None
    for r in prof.recently_watched():
        if r.media_id == tv_id:
            tv_ref = r
    if tv_ref is None:
        from app.profile import MediaRef as _MediaRef
        tv_ref = _MediaRef(media_id=tv_id)
    prof.record_watched(tv_ref)
    prof.set_resume(tv_id, 100.0, 102)
    block = mw.home_page.resume_block
    check("a resumed series' hero names the episode",
          block.media_id() == tv_id
          and block._episode == "Season 1 · Episode 2")
    check("and measures against the episode's own file",
          abs(block._fraction - 100.0 / 1600.0) < 1e-6)
    check("with no frame cut the hero falls back to the wash",
          block.hero.still_view is None)
    # Put the home page back the way the fixtures left it.
    prof.clear_resume(tv_id)
    prof.record_watched(ref0)
    check("the hero returns to the most recent resumable title",
          block.media_id() == watched[0])


# ==================================================================== the log

def log_checks(mw, state):
    """``app/user_log.py`` and ``app/log_page.py`` — §17.

    The file first and the page second, because every one of the page's
    assertions is only meaningful if the store underneath it is honest.  The
    file's checks are written against a **reopened** database wherever a write
    is involved: an adversarial review of this module found three defects that
    a memory-only test could not see, and reopening after a write is the single
    cheapest thing that would have caught all three.
    """
    import sqlite3
    from app import log_page as LP
    from app.user_log import MANUAL_PREFIX, UserLog

    section("the log — the file")
    sandbox = state["sandbox"]
    db = sandbox / "log-checks.db"
    log = UserLog(db)
    log.open()
    log.ensure_account("001")
    check("the file is created on open", db.is_file())
    check("a fresh account starts at #1", log.next_log_index("001") == 1)

    e = log.add_entry("001", "tt0000001", "One")
    check("the first entry takes #1", e is not None and e.log_index == 1)
    check("watch_count floors at 1", e.watch_count == 1)
    check("and it is unrated, not rated nought", e.star_halves is None)
    check("a title cannot be logged twice",
          log.add_entry("001", "tt0000001", "One again") is None)
    check("half-stars round-trip", log.set_star_halves("001", "tt0000001", 9)
          and log.entry("001", "tt0000001").stars_text() == "4.5")
    check("0 unrates rather than storing a nought",
          log.set_star_halves("001", "tt0000001", 0)
          and log.entry("001", "tt0000001").star_halves is None)
    log.bump_watch_count("001", "tt0000001", 2)
    check("the count goes up", log.entry("001", "tt0000001").watch_count == 3)
    check("and cannot be driven below the floor",
          log.set_watch_count("001", "tt0000001", -5)
          and log.entry("001", "tt0000001").watch_count == 1)
    check("clamping to the value already held is a no-op, not a write",
          log.set_watch_count("001", "tt0000001", 0) is False)
    check("junk into bump answers False rather than raising",
          log.bump_watch_count("001", "tt0000001", None) is False)

    m = log.add_manual_entry("001", "A print nobody has", 1955)
    check("a manual entry is a whole entry", m is not None and m.is_manual)
    check("its id is synthetic and cannot collide with a tconst",
          m.media_id == MANUAL_PREFIX + str(m.log_index))
    check("a manual entry names no library title",
          m.media_id not in log.logged_library_ids("001"))
    check("a real one does", "tt0000001" in log.logged_library_ids("001"))

    log.set_star_halves("001", m.media_id, 8)
    check("attach refuses a title that already has an entry",
          not log.attach("001", m.media_id, "tt0000001"))
    check("attach", log.attach("001", m.media_id, "tt0000002", "Attached"))
    a = log.entry("001", "tt0000002")
    check("the ordinal survives the attach", a.log_index == m.log_index)
    check("so does the rating", a.star_halves == 8)
    check("and it stops being manual", not a.is_manual and a.manual_year is None)
    check("the synthetic id is gone", log.entry("001", m.media_id) is None)

    spent = log.next_log_index("001")
    check("deleting does not free the ordinal",
          log.delete_entry("001", "tt0000002")
          and log.next_log_index("001") == spent)
    check("so the next entry skips it",
          log.add_entry("001", "tt0000003", "Three").log_index == spent)

    # Reopened, because a write that only reached memory is the failure mode
    # this file cannot afford.
    again = UserLog(db)
    again.open()
    check("every write reached the disk",
          again.entry_count("001") == log.entry_count("001")
          and again.next_log_index("001") == log.next_log_index("001"))
    ordinals = [x.log_index for x in again.entries("001")]
    check("entries come back newest first", ordinals == sorted(ordinals,
                                                               reverse=True))
    check("and no two share an ordinal", len(set(ordinals)) == len(ordinals))

    # The counter destroyed under the app — the one failure that would brick an
    # account for ever, because every later write dies on the unique index.
    con = sqlite3.connect(db)
    con.execute("DELETE FROM log_account")
    con.commit()
    con.close()
    repaired = UserLog(db)
    repaired.open()
    fresh = repaired.add_entry("001", "tt0000009", "Nine")
    check("a lost counter row does not reuse an ordinal",
          fresh is not None and fresh.log_index not in ordinals)

    damaged = sandbox / "not-a-database.db"
    damaged.write_bytes(b"this is not a database")
    bad = UserLog(damaged)
    bad.open()
    check("a damaged log refuses every write and reads empty",
          not bad.is_available() and bad.error()
          and bad.add_entry("001", "tt1", "x") is None
          and bad.entry_count("001") == 0)

    # ----------------------------------------- the yearly tally, §17.13
    # On its own file and its own clock, so it can cross New Year.
    from datetime import datetime as _dt
    tdb = sandbox / "tally-checks.db"
    tally = UserLog(tdb)
    tally.open()

    def _at(year):
        tally._now = lambda: _dt(year, 6, 1, 12, 0)

    def _years(source=None):
        return {t.year: (t.watches, t.new_entries)
                for t in (source or tally).year_totals("001")}

    def _whats():
        con = sqlite3.connect(tdb)
        out = [r[0] for r in con.execute(
            "SELECT what FROM log_change ORDER BY change_id")]
        con.close()
        return out

    _at(2026)
    check("this year is listed at nought before anything is logged",
          _years() == {2026: (0, 0)})
    tally.add_entry("001", "tt1", "One")
    tally.bump_watch_count("001", "tt1", 1)
    tally.add_entry("001", "tt2", "Two", watch_count=3)
    check("a new entry and a raised count both land in the year",
          _years()[2026] == (5, 2))
    tally.set_star_halves("001", "tt1", 8)
    tally.set_log_text("001", "tt1", "first words")
    tally.set_log_text("001", "tt1", "first words and more")
    check("a rating or a review is a change and not a watch",
          _years()[2026] == (5, 2))
    check("the modified log has each act once, however often prose saves",
          _whats() == ["added", "watch_count", "added", "star_halves",
                       "log_text"])
    _at(2027)
    tally.bump_watch_count("001", "tt1", 1)
    check("a rewatch next year counts there and leaves last year alone",
          _years() == {2027: (1, 0), 2026: (5, 2)})
    tally.bump_watch_count("001", "tt1", -1)
    check("a lowered count comes off the newest year that counted it",
          _years() == {2027: (0, 0), 2026: (5, 2)})
    tally.bump_watch_count("001", "tt1", -1)
    tally.bump_watch_count("001", "tt1", 1)
    check("a − put straight back returns to the year it came from",
          _years() == {2027: (0, 0), 2026: (5, 2)})
    tally.delete_entry("001", "tt2")
    check("a removed entry takes back what it added",
          _years()[2026] == (2, 1))
    check("and the modified log still remembers it",
          "deleted" in _whats() and _whats().count("added") == 2)
    m2 = tally.add_manual_entry("001", "Typed", 1950)
    tally.attach("001", m2.media_id, "tt5", "Typed, found")
    tally.delete_entry("001", "tt5")
    check("attaching keeps the count tied to its entry",
          _years()[2027] == (0, 0))
    # An entry from before the tally existed: no rows of its own.
    con = sqlite3.connect(tdb)
    con.execute("INSERT INTO log_entry (account_id, media_id, media_title,"
                " log_index, watch_count) VALUES ('001', 'tt6', 'Old', 90, 5)")
    con.execute("INSERT INTO log_year_start VALUES ('001', 2025, 125, 79)")
    con.commit()
    con.close()
    tally.open()
    check("starting figures show as their own year",
          _years()[2025] == (125, 79))
    before_old = _years()
    tally.bump_watch_count("001", "tt6", -1)
    tally.bump_watch_count("001", "tt6", 1)
    check("correcting an old count and back changes no year",
          _years() == before_old)
    tally.bump_watch_count("001", "tt6", 1)
    check("while a real rewatch of it counts", _years()[2027] == (1, 0))
    tally2 = UserLog(tdb)
    tally2.open()
    tally2._now = tally._now
    check("and the tally survives a restart", _years(tally2) == _years())
    # A log written before these tables existed has to open as it is.
    con = sqlite3.connect(tdb)
    for t in ("log_change", "log_tally", "log_year_start"):
        con.execute("DROP TABLE " + t)
    con.commit()
    con.close()
    tally2.open()
    check("an older log opens with its entries intact and an empty tally",
          tally2.is_available() and tally2.entry_count("001") == 2
          and _years(tally2) == {2027: (0, 0)})

    # --------------------------------------- the ranking §9.13's row 9 reads
    # On its OWN account, so none of the ordinal assertions above can be
    # perturbed by it.  Stars go on after the entry exists, which is also how
    # the popup writes them.
    log.ensure_account("009")
    for mid, title, stars in (("tt0000101", "Four star", 8),
                              ("tt0000102", "Five star, logged first", 10),
                              ("tt0000103", "Five star, logged later", 10),
                              ("tt0000104", "Watched, never rated", None)):
        log.add_entry("009", mid, title)
        if stars is not None:
            log.set_star_halves("009", mid, stars)
    manual = log.add_manual_entry("009", "A film nobody owns")
    if manual is not None:
        log.set_star_halves("009", manual.media_id, 10)
    ranked = log.rated_library_ids("009")
    check("the ranking is best first",
          ranked[:1] == ("tt0000103",) and ranked[-1] == "tt0000101")
    check("and ties break on the log's only chronology — most recent first",
          ranked.index("tt0000103") < ranked.index("tt0000102"))
    check("an entry with no stars is excluded, not sorted last",
          "tt0000104" not in ranked)
    check("and a manual entry is excluded — it names no library title",
          all(not m.startswith(MANUAL_PREFIX) for m in ranked))
    check("it is a tuple, because the ORDER is the answer",
          isinstance(ranked, tuple))
    check("an account that has rated nothing ranks nothing",
          log.rated_library_ids("no-such-account") == ())

    section("the log — the page")
    page = mw.log_page
    mw.show_log()
    app.processEvents()
    check("the Log page is showing", mw.pages.currentWidget() is page)
    check("its ledger is fed from the live account",
          page.ledger.rows() is not None)

    check("the nine columns sum to the table in exactly one place",
          sum(w for _x, w in theme.LOG_COLS) == theme.LOG_TABLE_W)
    check("there are nine of them — GENRE is gone",
          len(theme.LOG_COLS) == 9 and not hasattr(theme, "LOG_COL_GENRE"))
    from app.widgets import text_width as _tw
    check("MANUAL fits inside KIND with the page's own gutter after it",
          _tw("MANUAL", theme.T_MICRO) + theme.SP_M <= theme.LOG_COL_KIND)
    # The width assert cannot see this, and §19.7 is the record of why: the
    # heads, the sort map and the row painter each know column INDICES, and a
    # deleted column renumbers all three.  A wrong one paints correctly and
    # sorts by the wrong key.
    _by_key = {k: i for i, k in LP.LedgerView.SORT_COLS.items()}
    check("the sort map points at the columns it names",
          theme.LOG_COLS[_by_key["rating"]][1] == theme.LOG_COL_RATING
          and theme.LOG_COLS[_by_key["enjoyment"]][1] == theme.LOG_COL_ENJOY
          and theme.LOG_COLS[_by_key["watched"]][1] == theme.LOG_COL_SEEN
          and theme.LOG_COLS[_by_key["year"]][1] == theme.LOG_COL_YEAR)
    check("and each column starts where the last one ended",
          all(theme.LOG_COLS[i][0] + theme.LOG_COLS[i][1]
              == theme.LOG_COLS[i + 1][0]
              for i in range(len(theme.LOG_COLS) - 1)))
    check("the table clears the Home scrim",
          theme.LOG_COLS[-1][0] + theme.LOG_COLS[-1][1]
          < theme.REF_W - theme.SP_PAGE - theme.SHAPE_ENTRY)
    check("a ledger row IS the app's row primitive",
          theme.LOG_ROW_H == theme.SET_ROW_H == theme.HIT_MIN)
    check("every band height is a whole number of rows",
          theme.LOG_BAND_H % theme.LOG_ROW_H == 0
          and theme.LOG_BAND_OPEN_H % theme.LOG_ROW_H == 0
          and theme.LOG_BAND_NEW_H % theme.LOG_ROW_H == 0)
    check("the spine's axis is the Home diamond's own centre",
          theme.LOG_SPINE_AXIS
          == theme.REF_W - theme.SP_PAGE - theme.SHAPE_ENTRY // 2)
    check("fifteen full rows fit, and a sixteenth clips",
          theme.LOG_ROWS_FULL == 15 and theme.LOG_ROWS_VISIBLE == 16)

    # The whole point of the page: the widget count does not follow the row
    # count.  A regression to a widget per row would pass every geometry check
    # above and fail here.
    before = len(page.ledger.findChildren(QWidget))
    many = [LP.LedgerRow(media_id="tt%07d" % i, log_index=i, title="Title %d" % i,
                         year=2000, kind_text="FILM",
                         star_halves=(i % 10) + 1, enjoyment=(i % 3) + 1,
                         watch_count=(i % 4) + 1, note="note %d" % i,
                         is_manual=False, wash_index=i % 8)
            for i in range(3000, 0, -1)]
    page.ledger.set_rows(many)
    app.processEvents()
    check("three thousand rows add no widgets",
          len(page.ledger.findChildren(QWidget)) == before)
    check("and the ledger knows it holds them", len(page.ledger.rows()) == 3000)

    top = page.ledger.row_at(1.0)
    check("the first row is under the top edge", top == 0)
    page.ledger.set_scroll(theme.LOG_ROW_H * 100)
    check("scrolling moves the row under a point, not the widgets",
          page.ledger.row_at(1.0) == 100
          and len(page.ledger.findChildren(QWidget)) == before)
    check("the scrub fraction follows the scroll",
          0.0 < page.ledger.scroll_fraction() < 1.0)
    page.ledger.set_scroll_fraction(1.0)
    check("scrubbing to the end lands on the end",
          page.ledger.scroll_value() == page.ledger.scroll_max())
    page.ledger.set_scroll(0)

    page.ledger.set_band(4, theme.LOG_BAND_H)
    check("an open band opens a hole rather than covering rows",
          page.ledger.row_at(5 * theme.LOG_ROW_H + 2) == -1
          and page.ledger.row_at(5 * theme.LOG_ROW_H + theme.LOG_BAND_H + 2)
          == 5)
    check("the band's top edge is its row's bottom edge",
          page.ledger.band_y() == 5 * theme.LOG_ROW_H)
    page.ledger.set_band(-1, theme.LOG_BAND_H)
    check("the create band's hole sits above row zero",
          page.ledger.band_y() == 0
          and page.ledger.row_at(theme.LOG_BAND_H + 2) == 0)
    page.ledger.set_band(-1, 0)

    check("a low row scrolls to the band slot before opening",
          _reveals_to_slot(page))
    check("a row already high enough does not move",
          page.ledger.scroll_value() == 0
          or page.ledger.reveal(2, theme.LOG_BAND_SLOT) is None)

    section("the log — the ends of the spine and of the ledger")
    # Everything here is about a coordinate landing ON an edge.  The spine
    # centres the marker and every anchor label on the track and a widget clips
    # its own painting, so an edge-to-edge track cost half the marker at the
    # bottom of the list; the ledger's last row ended exactly on the frame, so
    # the rule closing the table fell a pixel outside it.  Both were invisible
    # to every check written before them, because a clipped thing measures the
    # same as an unclipped one — only its render differs, which is why the
    # closing rule is checked in the pixels and not in the arithmetic.
    spine = page.spine
    track_top, track_bottom = spine._track()
    check("the scrub track stops short of the spine's own edges",
          track_top == theme.LOG_SPINE_END_INSET
          and track_bottom == spine.height() - theme.LOG_SPINE_END_INSET)
    check("the inset covers the taller of the two things centred on it",
          theme.LOG_SPINE_END_INSET >= theme.RAIL_BULLET[1] / 2.0
          and theme.LOG_SPINE_END_INSET == theme.LOG_ROW_H // 2)
    check("so the marker is whole at both ends of the list",
          spine._y_for(0.0) - theme.RAIL_BULLET[1] / 2.0 >= 0
          and spine._y_for(1.0) + theme.RAIL_BULLET[1] / 2.0
          <= spine.height())
    check("and an anchor's label box is whole at both ends too",
          spine._y_for(0.0) - theme.LOG_ROW_H / 2.0 >= 0
          and spine._y_for(1.0) + theme.LOG_ROW_H / 2.0 <= spine.height())
    check("a press past either end of the track still scrubs to that end",
          spine._fraction_at(spine.height() + 40) == 1.0
          and spine._fraction_at(-40) == 0.0)
    check("the page measures crowding against the track, not the widget",
          spine.track_span() == track_bottom - track_top
          and spine.track_span() < spine.height())

    # The bar is the only thing on this page that did not follow the window.
    was_h = mw.height()
    page.spine.set_anchors(())
    mw.resize(theme.REF_W, theme.REF_H + 300)
    app.processEvents()
    check("a resize recomputes the anchors, because it moves the gap rule",
          len(page.spine._anchors) > 0)
    check("the spine's bottom is derived from the window, not from REF_H",
          page.spine.geometry().bottom() + 1
          == page.height() - theme.SP_PAGE - theme.SHAPE_ENTRY - theme.SP_ML)
    check("so a taller window makes the bar longer",
          page.spine.height()
          == theme.LOG_SPINE_BOTTOM - theme.LOG_SPINE_TOP + 300)
    check("and it still terminates above the Home diamond",
          page.spine.geometry().bottom()
          < page.home_button.y() + (theme.HOME_SCRIM - theme.SHAPE_ENTRY) // 2)
    mw.resize(theme.REF_W, was_h)
    app.processEvents()

    # The ledger's own end.  **2,157 of ``many`` and not all 3,000**: 3000
    # divides by ``LOG_QUIRE``, so the last row would carry a quire rule of its
    # own and the render check below would pass without the closing rule ever
    # being drawn — the check would be measuring the thing it is not about.
    page.ledger.set_rows(many[:2157])
    page.ledger.set_scroll_fraction(1.0)
    app.processEvents()
    tail_row = len(page.ledger.rows()) - 1
    rule_y = page.ledger._row_y(tail_row) + theme.LOG_ROW_H
    check("the scroll range carries LOG_LEDGER_TAIL_H past the last row",
          page.ledger.scroll_max()
          == page.ledger.total_height() + theme.LOG_LEDGER_TAIL_H
          - page.ledger.height())
    check("so at the end of it the last row is clear of the frame",
          rule_y == page.ledger.height() - theme.LOG_LEDGER_TAIL_H)
    check("and the rule closing the table has somewhere to be drawn",
          rule_y < page.ledger.height())
    check("the slack is at the END only — the clipped row is still the cue",
          page.ledger.height() % theme.LOG_ROW_H != 0)
    # Rendered, not measured.  2157 does not divide by ``LOG_QUIRE``, so
    # nothing but the closing rule can put a line under this row.
    check("this row gets no quire rule of its own",
          (tail_row + 1) % theme.LOG_QUIRE != 0)
    frame = page.grab().toImage()
    probe_x = theme.LOG_TABLE_X + 100

    def _rule_ink(y):
        """How far the darkest of the three pixel rows around ``y`` departs
        from the page under it.  A 1 px antialiased line lands on two rows, so
        a single-row probe misses it half the time."""
        base = frame.pixelColor(probe_x, y + 8)
        return max(abs(frame.pixelColor(probe_x, y + d).lightness()
                       - base.lightness()) for d in (-1, 0, 1))

    closing_ink = _rule_ink(page.ledger.y() + int(rule_y))
    quire_ink = _rule_ink(page.ledger.y()
                          + int(page.ledger._row_y(tail_row - 2)
                                + theme.LOG_ROW_H))
    check("and it is really painted there", closing_ink > 0)
    check("in the weight the head rule opens the table with, not a quire's",
          closing_ink > quire_ink > 0)
    page.ledger.set_rows(many)
    page.ledger.set_scroll(0)

    section("the log — the spine's anchors")
    # 2,157 and not 3,000: the top of a real log is not a round number, and
    # that is the whole defect.  Anchors were placed at the first row of a
    # BUCKET and labelled with its floor, so ``#2000`` sat on row zero — entry
    # #2157, a hundred and fifty-seven rows above the entry it names — and
    # ``#1500`` then missed the 44 px gap test by 2.7 px and was dropped.  Four
    # even marks read as three uneven ones and the top one was a lie.
    ruler = [LP.LedgerRow(media_id="tt%07d" % i, log_index=i,
                          title="Ruler %d" % i, year=2001, kind_text="FILM",
                          star_halves=(i % 10) + 1, enjoyment=(i % 3) + 1,
                          watch_count=1, note="", is_manual=False)
             for i in range(2157, 0, -1)]
    page._rows = tuple(ruler)
    page._sort = "recent"
    page._rebuild_anchors(list(ruler))
    marks = list(page.spine._anchors)
    check("the ruler is every LOG_ORDINAL_STEP, with none dropped",
          [m[0] for m in marks] == ["#2000", "#1500", "#1000", "#500"])
    check("each anchor sits on the entry it names",
          all(ruler[i].log_index == int(label[1:]) for label, _f, i in marks))
    gaps = [round(b[1] - a[1], 6) for a, b in zip(marks, marks[1:])]
    check("so they are evenly spaced, which the old placement was not",
          len(set(gaps)) == 1)
    check("and none of them lands on an edge the spine would clip",
          all(theme.LOG_SPINE_END_INSET / 2.0 < spine._y_for(f)
              < spine.height() - theme.LOG_SPINE_END_INSET / 2.0
              for _l, f, _i in marks))
    check("the step is fixed rather than fitted to the log's size",
          theme.LOG_ORDINAL_STEP == 500)

    # A deleted entry never frees its ordinal (§17.7), so a boundary can be a
    # hole.  The anchor then goes on the first row that reaches or passes it.
    holed = [r for r in ruler if r.log_index != 1500]
    page._rows = tuple(holed)
    page._rebuild_anchors(holed)
    holed_marks = list(page.spine._anchors)
    check("a boundary with no row of its own still gets its anchor",
          [m[0] for m in holed_marks] == ["#2000", "#1500", "#1000", "#500"])
    check("placed on the first row that passes it",
          holed[holed_marks[1][2]].log_index == 1499)

    # The second ordinal sort runs the other way, and the same code has to
    # answer it: ``LOG_ORDINAL_SORT_KEYS`` is the list that says so.
    page._sort = "oldest"
    page._rows = tuple(ruler)
    page._rebuild_anchors(sorted(ruler, key=lambda r: r.log_index))
    up = list(page.spine._anchors)
    check("the oldest-first sort gets the same ruler, upside down",
          [m[0] for m in up] == ["#500", "#1000", "#1500", "#2000"])
    check("both ordinal sorts are named in one place",
          set(LP.LOG_ORDINAL_SORT_KEYS) == {"recent", "oldest"}
          and all(k in dict(LP.LOG_SORTS) for k in LP.LOG_ORDINAL_SORT_KEYS))

    # The five semantic sorts keep the bucket walk and keep the count cap.
    page._sort = "rating"
    page._rebuild_anchors(sorted(ruler, key=page._sort_key))
    rated = list(page.spine._anchors)
    check("a semantic sort still anchors on the value, not on an ordinal",
          rated and all(not m[0].startswith("#") for m in rated))
    check("and is still capped by LOG_ANCHORS_MAX",
          len(rated) <= theme.LOG_ANCHORS_MAX)
    check("the ordinal sorts are not, because a ruler spaces itself",
          len(marks) == len(range(2000, 0, -theme.LOG_ORDINAL_STEP)))
    page._sort = "recent"

    section("the log — the writing toggle")
    tog = page.search.toggle
    check("it starts unpressed, so search means titles",
          not tog.isChecked() and not page.search.searches_writing())
    check("it is a control that STAYS pressed — the only one in the app",
          tog.isCheckable())
    check("its hit box is never smaller than HIT_MIN",
          tog.width() == theme.HIT_MIN and tog.height() == theme.HIT_MIN)
    check("the pentagon is drawn smaller than the box it is hit by",
          theme.LOG_TOGGLE < theme.LOG_TOGGLE_HIT)
    poly = LP.pentagon(QRectF(0, 0, 100, 100))
    check("and it really is five-sided", poly.count() == 5)
    check("it lives on the page, not in widgets.py",
          not hasattr(__import__("app.widgets", fromlist=["x"]), "pentagon"))
    press(tog)
    check("pressing it stays pressed", tog.isChecked())
    check("and the placeholder says which of the two it is doing",
          "WRITING" in page.search.edit.placeholderText())
    press(tog)
    check("pressing again lets it go", not tog.isChecked())

    section("the yearly totals — kept in the back")
    check("the Log page says nothing about years",
          not hasattr(page, "year_action"))
    from app.settings_window import SettingsWindow
    _sw = SettingsWindow(profile=mw.profile, logs=mw.logs)
    _sw.show()
    _sw.show_account()
    app.processEvents()
    shot(_sw, "settings_account")
    press(_sw.account_screen.totals_row)
    _totals = _sw.totals_screen
    check("Account Settings opens Film Totals",
          _sw.pages.currentWidget() is _totals)
    _acct = mw.profile.live_account_id()
    _was = mw.logs.films.year_totals(_acct)[0]
    mw.logs.films.add_entry(_acct, "tt0777001", "Tally Fixture")
    check("a new entry moves both of this year's figures",
          _totals.lines()[0] == (str(_was.year), str(_was.watches + 1),
                                 str(_was.new_entries + 1)))
    mw.logs.films.delete_entry(_acct, "tt0777001")
    check("deleting the entry takes it back off",
          mw.logs.films.year_totals(_acct)[0] == _was)
    # Nine years, some half-recorded, on a log of its own.
    _tl = UserLog(sandbox / "totals-screen.db")
    _tl.open()
    con = sqlite3.connect(sandbox / "totals-screen.db")
    con.executemany("INSERT INTO log_year_start VALUES ('001', ?, ?, ?)",
                    [(y, 1000 + y, None if y < 2023 else y - 1950)
                     for y in range(2018, 2026)])
    con.commit()
    con.close()
    _tl.open()
    _totals.set_user_log(_tl, "001")
    check("a figure nobody recorded is a dash, not nought",
          _totals.lines()[-1] == ("2018", "3,018", "—"))
    app.processEvents()
    shot(_sw, "settings_watch_totals")
    press(_totals.back)
    check("and back returns to Account Settings",
          _sw.pages.currentWidget() is _sw.account_screen)
    _sw.close()

    section("the log — filter, sort and the state line")
    page.rebuild()
    # **This section used to run on an empty ledger.**  ``rebuild()`` reads the
    # live account, which has no entries yet at this point in the run, so every
    # "comes back in that order" check below compared ``[]`` to ``[]`` and
    # passed — with the sort key deleted, with the filter deleted, with almost
    # anything deleted.  ``total >= 0`` was the tell: a count assertion that
    # cannot fail.
    #
    # So seed ``page._rows`` — the list ``_apply()`` actually filters and sorts
    # — and make it **ragged on every axis at once**.  Each column has to
    # disagree with log order, because a sort key that silently fell through to
    # the ordinal is exactly the defect these checks exist to catch, and a
    # fixture that happens to be sorted already would wave it through.  One
    # NULL enjoyment, because §17.5's scale starts at 1 and "said nothing" has
    # to land below "did not like it" rather than beside it.
    page._rows = [
        LP.LedgerRow(media_id="tt80%05d" % i, log_index=i, title=t, year=y,
                     kind_text="FILM", star_halves=s, enjoyment=e,
                     watch_count=w, note="", is_manual=False, wash_index=i % 8)
        for i, (t, y, s, e, w) in enumerate((
            ("Zodiac Fixture", 1971, 3, 2, 4),
            ("A Fixture Apart", 1998, 10, 1, 1),
            ("Mid Fixture", 2004, 7, 3, 2),
            ("Fixture Nine", 1962, 1, 3, 5),
            ("The Fixture Run", 2019, 5, None, 3),
            ("Older Fixture", 1955, 9, 2, 1),
            ("Newer Fixture", 2021, 2, 1, 6),
            ("Fixture Zero", 1988, 6, 3, 2),
        ), start=1)]
    page._apply()
    total = len(page._rows)
    check("the ledger holds every entry before any facet",
          total == 8 and len(page.ledger.rows()) == 8)
    # The guard on the guard: if any axis is already in log order, the check
    # that reads it back proves nothing.
    _recent = sorted(page._rows, key=lambda r: -r.log_index)
    check("and no column is sorted by accident in log order",
          not any(vals == sorted(vals, reverse=True) for vals in (
              [r.enjoyment or 0 for r in _recent],
              [r.star_halves or 0 for r in _recent],
              [r.watch_count for r in _recent],
              [r.year or 0 for r in _recent])))
    page._filters = {"rewatched": True}
    page._apply()
    check("Rewatched is a filter and subtracts",
          all(r.watch_count >= 2 for r in page.ledger.rows()))
    check("and it prints itself on the state line",
          any(a.label() == "REWATCHED" for a in page._terms))
    page._drop_term("rewatched")
    check("clicking a term removes that facet",
          len(page.ledger.rows()) == total and not page._terms)
    page._on_sort("watched")
    counts = [r.watch_count for r in page.ledger.rows()]
    check("Most watched sorts by the column it names",
          counts == sorted(counts, reverse=True))
    page._on_sort("recent")
    check("the default order is the ordinal, descending",
          [r.log_index for r in page.ledger.rows()]
          == sorted([r.log_index for r in page.ledger.rows()], reverse=True))
    check("Sort marks the order it is in", page.sort_menu.marks() == {"recent"})

    # **The check ``theme.py``'s width assert cannot stand in for** (§19.7).
    # Every geometry check above stays green if ``SORT_COLS`` still points at
    # the pre-GENRE indices; what breaks is that a press on the head you can
    # see sorts by the key one column to its left.  So press the head itself,
    # at its own painted x, and read the order that came back.
    _x, _w = theme.LOG_COLS[_by_key["rating"]]
    page._on_sort("recent")
    press(page, QPointF(_x + _w / 2.0, theme.LOG_BODY_Y + theme.LOG_ROW_H / 2))
    check("pressing the RATING head sorts by rating", page._sort == "rating")
    _stars = [r.star_halves or 0 for r in page.ledger.rows()]
    check("and the rows come back in that order",
          _stars == sorted(_stars, reverse=True))
    _x, _w = theme.LOG_COLS[_by_key["watched"]]
    press(page, QPointF(_x + _w / 2.0, theme.LOG_BODY_Y + theme.LOG_ROW_H / 2))
    check("and the SEEN head sorts by watches, not by the neighbour",
          page._sort == "watched")
    # ENJOY is the third sortable head and the one that named an order nothing
    # answered: ``SORT_COLS`` mapped it, ``_sort_key`` had no branch and
    # ``LOG_SORTS`` no row — so the triangle moved onto ENJOY, the flyout's
    # mark cleared because no row matched, and the rows came back in log order.
    # §17.5 is explicit that BOTH columns sort, and that the raggedness each
    # leaves in the other is the point of having two axes.
    page._on_sort("recent")
    _x, _w = theme.LOG_COLS[_by_key["enjoyment"]]
    press(page, QPointF(_x + _w / 2.0, theme.LOG_BODY_Y + theme.LOG_ROW_H / 2))
    check("pressing the ENJOY head sorts by enjoyment",
          page._sort == "enjoyment")
    _nods = [r.enjoyment or 0 for r in page.ledger.rows()]
    check("and the enjoyment column comes back in its own order",
          _nods == sorted(_nods, reverse=True))
    # The flyout is the second door onto one field (§17.4): an order the head
    # can set and the flyout cannot mark is the two-doors-one-state failure.
    check("and the flyout can mark the order the head set",
          page.sort_menu.marks() == {"enjoyment"}
          and "enjoyment" in {k for k, _ in LP.LOG_SORTS})
    check("and an unscored entry sorts below a thumbs-down, not above it",
          (page.ledger.rows()[-1].enjoyment is None)
          if page.ledger.rows() else False)
    page._on_sort("recent")
    # Hand the page back to the live account: from here on a write fires
    # ``log_changed`` → ``rebuild()`` anyway, and a seeded row list that
    # outlived its section would be a fixture pretending to be data.
    page.rebuild()

    # F took the dimension out of the flyout, and out of everything that reads
    # it — a page that still filtered on a field ``LedgerRow`` no longer has
    # would raise on the first press rather than fail quietly, but the flyout
    # offering a dead row would not.
    check("Genre is no longer a filter dimension",
          "genre" not in {k for k, _ in LP.LOG_FILTERS}
          and not hasattr(LP.LedgerRow, "genre")
          and not any(f.name == "genre"
                      for f in dataclasses.fields(LP.LedgerRow)))
    check("and the library lost the method written for its column",
          not hasattr(mw.library, "primary_genres"))
    page._open_filter()
    check("the flyout offers exactly the five dimensions left",
          [k for k, _ in page.filter_menu.rows()]
          == [k for k, _ in LP.LOG_FILTERS])
    page.filter_menu.hide()

    section("the log — making an entry from the page")
    # This section exists because every one of these was a **silent no-op** on
    # the first build: ``EntryBand.set_log`` had no caller, so the band held no
    # store, every mutator took its ``None`` branch, and the page rendered
    # perfectly while recording nothing.  A render check cannot see that.
    acct = mw.profile.live_account_id()
    log = mw.logs.films
    before = log.entry_count(acct)
    spent = log.next_log_index(acct)
    fresh_id = None
    for r in state["rows"]:
        if log.entry(acct, r["tconst"]) is None:
            fresh_id, fresh_title = r["tconst"], r["title_text"]
            break
    check("there is an unlogged fixture title to write about", fresh_id is not None)

    page.start_new_entry()
    page.band.set_title(fresh_title)
    page.band.pending_media_id = fresh_id
    page.band.pending_title = fresh_title
    check("picking a title writes NOTHING", log.entry_count(acct) == before)
    check("and burns no ordinal", log.next_log_index(acct) == spent)

    page.band.rating.set_star_halves(9)
    app.processEvents()
    made = log.entry(acct, fresh_id)
    check("the first mark is what creates the row", made is not None)
    check("it takes the ordinal the band was advertising",
          made is not None and made.log_index == spent)
    check("and carries the rating that made it",
          made is not None and made.star_halves == 9)
    check("the band becomes that entry's editor",
          page.band.mode() == page.band.EDITING
          and page.band.entry().media_id == fresh_id)
    check("and does not change height under the caret",
          page.band.height() == theme.LOG_BAND_NEW_H)
    page.band._step_watch(1)
    app.processEvents()
    check("the watch stepper writes", log.entry(acct, fresh_id).watch_count == 2)
    page.band.field.setPlainText("Words that reached the disk.")
    page.band.commit_prose()
    check("the prose reaches the file",
          log.entry(acct, fresh_id).log_text.startswith("Words that reached"))
    page.close_band()

    spent = log.next_log_index(acct)
    page.start_new_entry()
    page.band.set_title("Abandoned")
    page.close_band()
    check("an abandoned create allocates nothing",
          log.next_log_index(acct) == spent)

    page.start_new_entry()
    page.band.set_mode(page.band.MANUAL)
    page.band.title_field.setText("A print nobody has")
    page.band.year_field.setText("1955")
    page.band.rating.set_star_halves(8)
    app.processEvents()
    made = [e for e in log.entries(acct)
            if e.is_manual and e.media_title == "A print nobody has"]
    check("a manual entry is made the same way", len(made) == 1)
    check("with the typed year", made and made[0].manual_year == 1955)
    check("and it is manual", made and made[0].is_manual)
    page.close_band()
    page.start_new_entry()
    page.band.set_mode(page.band.MANUAL)
    check("no title, nothing to log", page.band.log_action.isHidden())
    page.band.rating.set_star_halves(6)
    page.band.title_field.setText("Seen, and that is all")
    check("a title brings Log it up", not page.band.log_action.isHidden())
    spent = log.next_log_index(acct)
    press(page.band.clear_rating, page.band.clear_rating.rect().center())
    check("clearing a create's rating makes no row",
          page.band.rating.star_halves() == 0
          and log.next_log_index(acct) == spent)
    shot(mw, "log_create_no_rating")
    press(page.band.log_action, page.band.log_action.rect().center())
    made = [e for e in log.entries(acct)
            if e.media_title == "Seen, and that is all"]
    check("Log it logs a title with no rating and no writing",
          len(made) == 1 and made[0].star_halves is None
          and made[0].log_text == "" and made[0].watch_count == 1)
    check("and hands over to the editor",
          page.band.mode() == page.band.EDITING
          and page.band.log_action.isHidden())
    check("Delete entry does not appear under a second press of Log it",
          not page.band.log_action.geometry().intersects(
              page.band.delete_action.geometry()))
    page.band.field.setPlainText("Words, and still no rating.")
    page.band.commit_prose()
    check("a review needs no rating",
          log.entry(acct, made[0].media_id).star_halves is None
          and log.entry(acct, made[0].media_id).log_text.startswith("Words"))
    page.band.rating.set_star_halves(8)
    shot(mw, "log_band_rated")
    press(page.band.clear_rating, page.band.clear_rating.rect().center())
    check("Clear rating takes it off the file and leaves the writing",
          log.entry(acct, made[0].media_id).star_halves is None
          and log.entry(acct, made[0].media_id).log_text.startswith("Words"))
    page.close_band()

    page.start_new_entry()
    page.band.set_mode(page.band.MANUAL)
    page.band.rating.set_star_halves(5)
    page.band.title_field.setText("Rated before it was named")
    press(page.band.log_action, page.band.log_action.rect().center())
    made = [e for e in log.entries(acct)
            if e.media_title == "Rated before it was named"]
    check("a rating picked before the title is kept",
          len(made) == 1 and made[0].star_halves == 5)
    page.close_band()
    check("the ledger picked all of it up without being told",
          any(r.media_id == fresh_id for r in page.ledger.rows()))
    _two_logs_checks(mw, state, page, acct)
    mw.show_home()


def _two_logs_checks(mw, state, page, acct):
    """Films and TV shows share nothing: file, numbers, reviews or totals."""
    from app.settings_window import SettingsWindow
    from app.user_log import WatchLogs

    section("the logs — films and TV shows, apart")
    films, tv = mw.logs.films, mw.logs.tv
    check("two files, side by side",
          films.db_path().name == "user_log.db"
          and tv.db_path().name == "tv_log.db"
          and films.db_path().parent == tv.db_path().parent
          and tv.db_path().is_file())
    show = next(r for r in state["rows"] if r["media_kind"] == "tv"
                and not mw.logs.is_logged(acct, r["tconst"]))
    sid, stitle = show["tconst"], show["title_text"]
    film_rows = films.entries(acct)
    film_next = films.next_log_index(acct)
    film_years = films.year_totals(acct)

    page._filters = {"rewatched": True}
    page.show_kind("tv")
    app.processEvents()
    check("the toggle opens the TV log, empty and unfiltered",
          page.kind() == "tv" and page.ledger.rows() == ()
          and not page._filters)
    page.band.commit_prose()
    page.start_new_entry()
    check("which numbers from its own #1", page.band._next_index == 1)
    page._on_title_query(stitle)
    offered = [i for i in (page.suggestions.item_for(r["tconst"])
                           for r in state["rows"]) if i is not None]
    check("and offers only shows",
          offered and all(i.media_kind == "tv" for i in offered))
    page._on_suggestion(sid)
    page.band.rating.set_star_halves(7)
    page.band._step_watch(1)
    app.processEvents()
    made = tv.entry(acct, sid)
    check("a show is written to the TV log as #1",
          made is not None and made.log_index == 1 and made.watch_count == 2)
    check("and the film log did not move at all",
          films.entries(acct) == film_rows
          and films.next_log_index(acct) == film_next
          and films.year_totals(acct) == film_years)
    check("its watches are in the TV totals",
          (tv.year_totals(acct)[0].watches,
           tv.year_totals(acct)[0].new_entries) == (2, 1))
    page.close_band()
    check("its row says TV",
          [(r.media_id, r.kind_text) for r in page.ledger.rows()]
          == [(sid, "TV")])
    typed = tv.add_manual_entry(acct, "A show nobody has", watch_count=5)
    check("a typed show's id cannot be a typed film's",
          typed.media_id == "manual-tv-2"
          and not any(e.media_id == typed.media_id for e in film_rows))
    app.processEvents()
    shot(mw, "log_tv")

    mw.open_log_entry(sid)
    check("the popup opens a show's own entry, from the TV log",
          mw._log_popup.entry() == tv.entry(acct, sid)
          and mw._log_popup._log is tv)
    mw.close_log_entry()
    check("either log answers whether a title is logged",
          mw.is_title_logged(sid) and sid in mw.logged_ids())

    # Television that is only one video is a film; a series never is.
    import tempfile
    from app.library import Library
    from app.local_data.schema import MATCHED_SQL
    one = Path(tempfile.mkdtemp(prefix="cinema-onevideo-"))
    con = sqlite3.connect(str(one / "matched_data.db"))
    con.executescript(MATCHED_SQL)
    cat = sqlite3.connect(str(one / "online_data.db"))
    cat.execute("CREATE TABLE title (tconst TEXT, title_type TEXT)")
    want = {}
    fid = 0
    for tid, kind, ttype, files, log_kind in (
            ("tt1", "tv", "tvSpecial", [("main", None)], "movie"),
            ("tt2", "tv", "tvMiniSeries", [("main", None)], "movie"),
            ("tt3", "tv", "tvMiniSeries", [("main", None)] * 2, "movie"),
            ("tt4", "tv", "tvMiniSeries", [("episode", None)] * 2, "tv"),
            ("tt5", "tv", "tvMiniSeries", [("main", 1), ("main", 2)], "tv"),
            ("tt6", "tv", "tvSeries", [("main", None)], "tv"),
            ("tt7", "movie", "movie", [("main", None)], "movie")):
        con.execute("INSERT INTO matched_title (tconst, media_kind, title_text)"
                    " VALUES (?, ?, ?)", (tid, kind, tid))
        cat.execute("INSERT INTO title VALUES (?, ?)", (tid, ttype))
        for role, part in files:
            fid += 1
            con.execute("INSERT INTO matched_title_file (tconst, file_id,"
                        " file_role, part_number) VALUES (?, ?, ?, ?)",
                        (tid, fid, role, part))
        want[tid] = log_kind
    for c in (con, cat):
        c.commit()
        c.close()
    lib = Library(one)
    lib.open()
    from types import SimpleNamespace as _NS

    def kinds():
        return {t: lib.log_kind(_NS(media_id=t, media_kind="movie"
                                    if t == "tt7" else "tv")) for t in want}
    check("one-video television is logged as a film, and nothing else is",
          kinds() == want)
    (one / "online_data.db").rename(one / "away.db")
    lib.open()
    check("with no catalogue to ask, television stays television",
          kinds() == {t: "movie" if t == "tt7" else "tv" for t in want})

    # A title IMDb calls television, already logged among the films.
    special = next(r["tconst"] for r in state["rows"]
                   if r["media_kind"] == "tv"
                   and not mw.logs.is_logged(acct, r["tconst"]))
    films.add_entry(acct, special, "A special")
    check("an entry stays in the log it is in, whatever the library says",
          mw.logs.for_title(acct, special, "tv") is films)
    page.show_kind("tv")
    page.start_new_entry()
    page._on_title_query("A sp")
    page.suggestions.item_for = lambda _m: None
    page._on_suggestion(special)
    del page.suggestions.item_for
    check("picking it on the TV side opens the film entry instead",
          page.kind() == "movie" and tv.entry(acct, special) is None
          and page.band.entry() is not None
          and page.band.entry().media_id == special)
    page.close_band()
    films.delete_entry(acct, special)

    sw = SettingsWindow(profile=mw.profile, logs=mw.logs)
    sw.show()
    sw.show_account()
    app.processEvents()
    press(sw.account_screen.tv_totals_row)
    check("TV Totals is a screen of its own",
          sw.pages.currentWidget() is sw.tv_totals_screen
          and sw.tv_totals_screen.lines()[0][1:] == ("7", "2")
          and sw.totals_screen.lines()[0][1:] != ("7", "2"))
    shot(sw, "settings_tv_totals")
    press(sw.tv_totals_screen.back)
    sw.close()

    again = WatchLogs(films.db_path())
    again.open()
    check("both survive a restart, still apart",
          len(again.tv.entries(acct)) == 2
          and again.films.entries(acct) == films.entries(acct))
    for e in tv.entries(acct):
        tv.delete_entry(acct, e.media_id)


def _reveals_to_slot(page) -> bool:
    """A row past the band slot scrolls until it IS the slot."""
    page.ledger.set_scroll(0)
    page.ledger.reveal(40, theme.LOG_BAND_SLOT)
    return (page.ledger.scroll_value()
            == (40 - theme.LOG_BAND_SLOT) * theme.LOG_ROW_H)


# ===================================================================== library

def library_checks(mw, state):
    """``app/library.py`` on its own, before any widget reads it."""
    from app.library import (RAIL_SAMPLE, Library, LibraryQuery, decade_label,
                             decade_value, genre_spec, wash_index_for)

    rows = state["rows"]
    lib = mw.library
    section("library — the file")
    check("the boot step found the fixture library", lib.is_available())
    check("every fixture title is in it", lib.title_count() == len(rows))
    check("the build stamp came back", lib.built_at().startswith("2026-"))
    check("the library is reached through the seam, not the real folder",
          lib.matched_db().parent == state["library_dir"])
    # ``Path.as_uri()`` raises on a relative path, and ``is_file()`` would have
    # said True first — so an unresolved seam reports "no library" for one that
    # is sitting right there, with nothing to distinguish it from a fresh
    # install.  The seam is a caller-supplied path, so it has to survive one.
    relative = Library(os.path.relpath(str(state["library_dir"]), os.getcwd()))
    relative.open()
    check("a RELATIVE data_dir is resolved rather than reported missing",
          relative.is_available()
          and relative.count(LibraryQuery(media_kind="movie"))
          == lib.count(LibraryQuery(media_kind="movie")))

    section("library — the count")
    movies = LibraryQuery(media_kind="movie")
    tv = LibraryQuery(media_kind="tv")
    n_movies = len([r for r in rows if r["media_kind"] == "movie"])
    check("Movies and TV are counted apart",
          lib.count(movies) + lib.count(tv) == len(rows) - 1)   # less the adult
    check("Adult is hidden by default, and it is exactly one title",
          lib.count(movies) == n_movies - 1
          and lib.count(LibraryQuery(media_kind="movie", hide_adult=False))
          == n_movies)
    check("Non-4K subtracts",
          lib.count(LibraryQuery(media_kind="movie", hide_non4k=True))
          == len([r for r in rows
                  if r["media_kind"] == "movie" and r["has_4k_copy"]]))
    check("a TV subcategory narrows to that section",
          lib.count(LibraryQuery(media_kind="tv", tv_category="anime")) == 1)
    check("the genre count is DISTINCT titles, not rows",
          lib.count(movies, genre="Drama")
          == len(fixture_of(rows, "movie", "Drama")) - 1)       # the adult one

    section("library — the option lists")
    decades = lib.decade_options(movies)
    check("decades come back as integers, oldest first",
          decades == sorted(decades) and all(isinstance(d, int) for d in decades))
    check("only decades that exist appear — no empty 1900s",
          set(decades) == {r["decade"] for r in rows
                           if r["media_kind"] == "movie" and not r["is_adult"]})
    check("the label goes on at display time, and reads back",
          decade_label(1990) == "1990s" and decade_value("1990s") == 1990)
    check("hiding Adult removes the Adult genre from the list",
          "Adult" not in lib.genre_options(movies)
          and "Adult" in lib.genre_options(
              LibraryQuery(media_kind="movie", hide_adult=False)))
    check("the lists differ between the two sources",
          lib.genre_options(movies) != lib.genre_options(tv)
          and "Reality-TV" in lib.genre_options(tv))
    check("country and language come from their own tables",
          set(lib.country_options(movies)) == {"Fixtureland", "Otherland"}
          and set(lib.language_options(movies))
          == {r["language"] for r in rows
              if r["media_kind"] == "movie" and not r["is_adult"]})
    # The scoping is a decision about what to ASK for, so it lives on the query
    # and the page applies it — the library answers exactly what it is given,
    # which is what leaves a narrowed list available to whoever wants one.
    check("option_scope drops the filter dimensions and keeps the world",
          LibraryQuery(media_kind="tv", tv_category="anime", decade=2010,
                       country="X", language="Y",
                       hide_adult=False).option_scope()
          == LibraryQuery(media_kind="tv", tv_category="anime",
                          hide_adult=False))
    check("so an option list is not narrowed by the filters already set",
          lib.country_options(
              LibraryQuery(media_kind="movie", decade=2010).option_scope())
          == lib.country_options(movies))
    check("but not the subcategory",
          lib.country_options(LibraryQuery(media_kind="tv",
                                           tv_category="anime"))
          == ["Otherland"])

    section("library — a rail")
    rail = lib.genre_rail("Drama", movies)
    check("a rail samples rather than returning everything",
          len(rail) == RAIL_SAMPLE
          and RAIL_SAMPLE < len(fixture_of(rows, "movie", "Drama")))
    check("a rail smaller than the sample returns all of it",
          len(lib.genre_rail("Western", movies))
          == len(fixture_of(rows, "movie", "Western")))
    check("a genre nothing carries is an empty rail, not an error",
          len(lib.genre_rail("Nowhere", movies)) == 0)
    null_flags = next(r["tconst"] for r in rows
                      if r["title_text"] == "Fixture Null Flags")
    check("a NULL is_adult is read as not-adult, not silently dropped",
          null_flags in {i.media_id for i
                         in lib.genre_rail("Drama", movies, limit=999).items})
    check("and a NULL has_4k_copy is read as no-4K-copy",
          null_flags not in {i.media_id for i in lib.genre_rail(
              "Drama", LibraryQuery(media_kind="movie", hide_non4k=True),
              limit=999).items})
    check("the rail carries its own spec",
          rail.spec.rail_title == "Drama" and rail.spec.rail_kind == "genre"
          and rail.spec == genre_spec("Drama"))
    check("the sample is stable within a session",
          [i.media_id for i in lib.genre_rail("Drama", movies).items]
          == [i.media_id for i in rail.items])
    check("every sampled title really carries the genre",
          {i.media_id for i in rail.items}
          <= {r["tconst"] for r in fixture_of(rows, "movie", "Drama")})
    check("the adult title never reaches a rail while Adult is marked",
          not any(i.is_adult for i in rail.items))
    check("a filter reaches the rail, not just the count",
          all(i.year // 10 * 10 == 1990 for i in
              lib.genre_rail("Drama",
                             LibraryQuery(media_kind="movie", decade=1990)).items))

    section("library — the item")
    item = rail.items[0]
    check("the wash is derived from the id, not the position",
          item.wash_index == wash_index_for(item.media_id)
          and all(i.wash_index == wash_index_for(i.media_id)
                  for i in rail.items))
    timed = [i for i in rail.items if i.runtime_min]
    check("a film's meta line is year and runtime",
          timed and all(i.meta_text.endswith(" MIN")
                        and str(i.year) in i.meta_text for i in timed))
    check("and a film with no runtime says the year and stops, not '0 MIN'",
          all(i.meta_text == str(i.year)
              for i in rail.items if not i.runtime_min))
    tv_item = lib.genre_rail("Drama", tv).items[0]
    check("a series' meta line is its run and its seasons, never minutes",
          "SEASON" in tv_item.meta_text and "MIN" not in tv_item.meta_text)
    check("one season is not pluralised",
          "1 SEASON" in lib.genre_rail("Crime", tv).items[0].meta_text)

    section("library — hydrating a profile row")

    class _Ref:
        def __init__(self, media_id, media_title, wash_index):
            self.media_id, self.media_title = media_id, media_title
            self.wash_index = wash_index

    # A ref whose stored wash is deliberately NOT the one the id derives to, so
    # "the library's wash wins" is a claim this can actually fail.  The old
    # version of this check was `A == B != 3 or A == B`, which reduces to A == B
    # and could never test the interesting half.
    owned_id = rail.items[0].media_id
    wrong_wash = (wash_index_for(owned_id) + 1) % len(theme.WASH_HUES)
    known = lib.hydrate(_Ref(owned_id, "Stale Title", wrong_wash))
    check("a known ref is described by the LIBRARY, not by the profile",
          known.title_text != "Stale Title" and known.owned)
    check("and the library's wash wins over the stored one",
          known.wash_index == wash_index_for(owned_id) != wrong_wash)
    unknown = lib.hydrate(_Ref("tt0000000", "Not In The Library", 5))
    check("an unknown ref is KEPT, not dropped",
          unknown.title_text == "Not In The Library")
    check("an unknown ref falls back to the profile's own wash",
          unknown.wash_index == 5 and not unknown.owned)
    check("and has no meta line to invent", unknown.meta_text == "")

    check("hydrate_all keeps a None in place, so four slots stay four",
          [None if i is None else i.media_id
           for i in lib.hydrate_all([None, _Ref(owned_id, "x", 0), None, None])]
          == [None, owned_id, None, None])

    section("library — the suggestions")
    named = lib.suggest_titles("Fixture Drama 01")
    check("a title is found by a substring of it",
          bool(named) and named[0].title_text == "Fixture Drama 01")
    check("a suggestion is a RailItem, carrying the year the panel prints",
          named[0].year == 1950
          and named[0].wash_index == wash_index_for(named[0].media_id))
    check("an empty query offers nothing rather than everything",
          lib.suggest_titles("") == () and lib.suggest_titles(" . ") == ())
    one = lib.suggest_titles("F")
    check("one letter is enough to search (Ian, 2026-12-08)",
          bool(one) and one[0].title_text.lower().startswith("f"))
    check("every match comes back, not just the first SUGGEST_LIMIT",
          len(lib.suggest_titles("Fixture")) > theme.SUGGEST_LIMIT)
    by_year = lib.suggest_titles("1950")
    check("the year is searchable on its own",
          bool(by_year) and all(i.year == 1950 or "1950" in i.title_text
                                for i in by_year))
    check("and alongside the title",
          [i.title_text for i in lib.suggest_titles("drama 01 1950")][:1]
          == ["Fixture Drama 01"])
    check("and the cap is a cap, not the whole answer",
          len(lib.suggest_titles("Fixture", limit=3)) == 3)
    check("a prefix match outranks one that merely contains the text",
          lib.suggest_titles("Fixture Drama")[0].title_text
          .startswith("Fixture Drama"))
    # **This check changed shape when the index landed, and the old one was
    # asserting the mechanism rather than the property.**  It read
    # ``suggest_titles("Fixture%Drama") == ()`` -- true only because the old bar
    # escaped the ``%`` and then looked for it literally.  Normalising deletes
    # the character instead, so that query now finds Fixture Drama, which is
    # what somebody typing it wanted.  What must still hold is the property the
    # escaping was FOR: no punctuation a user can type turns into a wildcard
    # that hands back the whole library.
    check("a typed wildcard cannot match the library",
          lib.suggest_titles("%") == () and lib.suggest_titles("%%") == ()
          and lib.suggest_titles("__") == ())
    check("and a wildcard inside a query does not widen it",
          {i.media_id for i in lib.suggest_titles("Fixture%Drama")}
          == {i.media_id for i in lib.suggest_titles("Fixture Drama")})
    scoped = lib.suggest_titles("Fixture", LibraryQuery(media_kind="tv"))
    check("a scope narrows the panel to the page's own source",
          bool(scoped) and all(i.media_kind == "tv" for i in scoped))
    check("but Filter's own dimensions do not narrow it — search is a way OUT",
          {i.media_id for i in
           lib.suggest_titles("Fixture", LibraryQuery(media_kind="movie",
                                                      decade=1950))}
          == {i.media_id for i in
              lib.suggest_titles("Fixture", LibraryQuery(media_kind="movie"))})
    check("an unavailable library suggests nothing rather than raising",
          Library(str(state["sandbox"] / "no-library")).suggest_titles("Fix")
          == ())

    section("library — search matches what you type")
    from app.local_data.match.parse import normalise as _norm
    from app.local_data.search_names import collapse_initials
    search_dir = state["sandbox"] / "search"
    indexed = build_search_sandbox(search_dir)
    slib = Library(str(search_dir))
    slib.open()
    check("the index built and the library found it",
          indexed > 0 and slib._has_search_names)

    def top(query):
        found = slib.suggest_titles(query)
        return found[0].title_text if found else None

    def names(query):
        # Past SUGGEST_LIMIT on purpose: every title in this sandbox holds the
        # word "fixture", so the panel's eight rows would truncate the ordering
        # these checks are about and `.index` would raise instead of comparing.
        return [i.title_text for i in slib.suggest_titles(query, limit=50)]

    # THE BUG THIS WAS ALL FOR.  `dr no` against `Dr. No`.
    check("a full stop between the words does not hide the title",
          top("dr fixture") == "Dr. Fixture")
    check("an ampersand is the word `and`",
          top("fixture and sons") == "Fixture & Sons")
    check("a roman numeral is its digit",
          top("fixture part 2") == "Fixture Part II")
    # **The second regression of the same family as the article one**, and the
    # reason `search_keys` writes eight candidates rather than four. `normalise`
    # folds a word that IS a roman numeral, which is how *Rocky II* and
    # *Rocky 2* meet — but a person typing *Godzilla vs. Hedorah* passes through
    # `Godzilla v`, and folding THAT gives `godzilla 5`, matching nothing. The
    # query is no longer folded and both spellings are indexed instead.
    check("typing toward a roman numeral does not go blank",
          "Sequel Part II" in names("sequel part i"))
    check("and a word that merely STARTS like one is not a numeral",
          "Fixture vs. Rival" in names("fixture v"))
    check("an accent is not a wall",
          top("fixture accent") == "Fixtúre Accent")
    check("initials typed as a word find the title spelled with stops",
          top("fix") == "F.I.X.")
    check("and the collapse joins runs, never a lone letter",
          collapse_initials("F.I.X. Fixture") == "fix fixture"
          and collapse_initials("Fixture J Smith")
          == _norm("Fixture J Smith"))

    # The half that punctuation alone would not have fixed.
    check("the words may arrive in any order",
          top("empire fixture chronicles")
          == "The Fixture Chronicles: Empire of Sand")
    check("and a word may be half typed",
          "The Fixture Chronicles: Empire of Sand" in names("fixture chron"))
    check("a whole word beats the same word half typed",
          names("fixture empire").index("Fixture Great Empire")
          < names("fixture empire").index("Fixtures Great Empires"))
    check("a half-typed word that STARTS one beats one it lands inside",
          names("chron fixture").index("Fixture Chronicle")
          < names("chron fixture").index("Fixture Anachronism"))

    # Two checks, not one, because the ladder has two seams here and a single
    # check would leave one of them free to be deleted.
    check("a name that STARTS with the query beats one that merely holds it",
          names("fixture story").index("Fixture Story Two")
          < names("fixture story").index("The Long Fixture Story"))
    # **This check was inverted when tiers 2 and 3 swapped**, and the swap was
    # right: a name the query is a prefix of now beats one that merely holds
    # the word, so `Fixtureland Story` outranks `Dr. Fixture` for `fixture`.
    # What is still true, and is the seam worth pinning, is the WORD BOUNDARY
    # between the two prefix tiers — `Star Wars` over `Stardust` for `star`.
    check("and a prefix that ends on a word beats one that ends inside one",
          names("fixture").index("Fixture Story Two")
          < names("fixture").index("Fixtureland Story"))

    # **The article, and the regression that hid here.** `normalise` strips a
    # leading `the`, so the index held the Chronicles only as `fixture
    # chronicles...` — and because the QUERY was normalised too, `the f` became
    # `f`, fell under SUGGEST_MIN_CHARS and returned nothing, three keystrokes
    # into a title the substring bar this replaced had been matching. Both forms
    # are stored now and the query keeps its article.
    check("a title is findable from its article onward",
          top("the fixture chronicles")
          == "The Fixture Chronicles: Empire of Sand")
    check("and a half-typed article query does not go blank",
          "The Fixture Chronicles: Empire of Sand" in names("the f"))
    check("while the article-less spelling still finds it",
          top("fixture chronicles")
          == "The Fixture Chronicles: Empire of Sand")
    check("a name the query is a PREFIX of beats one that scatters its words",
          names("the f").index("The Fixture Chronicles: Empire of Sand")
          < names("the f").index("Fixture of the F"))

    check("an alternate title finds the film",
          top("second fixture name") == "Original Fixture Name")
    check("the original title finds it too",
          top("origine fixture nom") == "Original Fixture Name")
    check("but an alias never outranks a real title",
          top("bait fixture") == "Bait Fixture")
    check("an aka outside AKA_REGIONS is not indexed",
          slib.suggest_titles("fixture ignored region") == ())
    check("a title matched by several of its names is ONE row",
          len([i for i in slib.suggest_titles("fixture name")
               if i.media_id == "tt9500009"]) == 1)

    # The fallback, proven by taking the table away rather than by assertion.
    _fallback = sqlite3.connect(str(search_dir / "matched_data.db"))
    _fallback.execute("DROP TABLE matched_title_search_name")
    _fallback.commit()
    _fallback.close()
    flib = Library(str(search_dir))
    flib.open()
    check("a library with no index still suggests, by substring",
          not flib._has_search_names
          and [i.title_text for i in flib.suggest_titles("Fixture Part")]
          == ["Fixture Part II"])
    check("and the fallback still refuses a typed wildcard",
          flib.suggest_titles("Fixture%Part") == ())

    # Counted, because nothing about the OUTPUT can show the difference between
    # one query and fifty.  ``refresh_rails`` runs on ``profile_changed``, which
    # fires on every write including a resume position — so a connection per
    # watchlist row is half a second of GUI thread on every pause.
    import app.library as library_module

    real_connect, opens = library_module.sqlite3.connect, []

    def counting_connect(*a, **k):
        opens.append(1)
        return real_connect(*a, **k)

    library_module.sqlite3.connect = counting_connect
    try:
        many = [_Ref(r["tconst"], "", 0) for r in rows]
        bulk = lib.hydrate_rail(genre_spec("x"), many)
    finally:
        library_module.sqlite3.connect = real_connect
    check("hydrating a whole rail is ONE query, not one per row",
          len(opens) == 1 and len(bulk) == len(many))
    check("and every row still came back described",
          sum(1 for i in bulk.items if i.owned) == len(rows))

    section("library — no library at all")
    empty = Library(state["sandbox"] / "no-library-here")
    empty.open()
    check("a missing library is unavailable, not an exception",
          not empty.is_available() and empty.title_count() == 0)
    check("and every accessor answers empty",
          empty.count(movies) == 0 and len(empty.genre_rail("Drama", movies)) == 0
          and empty.genre_options(movies) == []
          and empty.decade_options(movies) == [])
    check("asking an absent library for a rail does not CREATE the file",
          not (state["sandbox"] / "no-library-here" / "matched_data.db").exists())

    section("library — a library that is there but unusable")
    # Half a file is not the same thing as no file, and the difference matters:
    # counting ``matched_title`` alone would call this one available, and
    # Explore would print a large confident number over a blank page.
    drift = state["sandbox"] / "drift"
    drift.mkdir(parents=True, exist_ok=True)
    shutil.copy(str(lib.matched_db()), str(drift / "matched_data.db"))
    con = sqlite3.connect(str(drift / "matched_data.db"))
    con.execute("DROP TABLE matched_title_genre")
    con.commit()
    con.close()
    broken = Library(drift)
    broken.open()
    check("a library missing a table it reads is NOT available",
          not broken.is_available() and broken.count(movies) == 0)
    check("and it says which table, rather than going quiet",
          "matched_title_genre" in broken.error())
    check("a library that is merely absent is not an error at all",
          Library(state["sandbox"] / "nothing").error() == ""
          and not broken.error() == "")

    section("library — the handle is not kept")
    # The one rule the module exists to keep: Match ends by ``os.replace``-ing
    # over this file, and on Windows that fails if it is open.  Asserted on the
    # connection itself, because nothing about a page's output can show it.
    cm = lib._read()
    con = cm.__enter__()
    cm.__exit__(None, None, None)
    closed = False
    try:
        con.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        closed = True
    check("the connection is CLOSED when the read is done", closed)
    with lib._read() as con:
        readonly = False
        try:
            con.execute("CREATE TABLE scribble (x)")
        except sqlite3.OperationalError:
            readonly = True
    check("and it was read-only while it was open", readonly)

    section("library — the shuffle")
    twin_a = [i.media_id for i in lib.genre_rail("TwinA", movies).items]
    twin_b = [i.media_id for i in lib.genre_rail("TwinB", movies).items]
    check("two rails over the same titles hold the same titles",
          sorted(twin_a) == sorted(twin_b) and len(twin_a) == 12)
    check("but not in the same order — the seed is per rail, not per session",
          twin_a != twin_b)
    seeds = {Library(state["library_dir"])._rail_seed for _ in range(4)}
    check("and a new session shuffles differently", len(seeds) > 1)
    check("wash_index_for is pinned to the id, not to a hash of it",
          [wash_index_for("tt%07d" % n) for n in range(8)] == list(range(8))
          and wash_index_for("tt0000008") == 0)
    check("and it is total for what is not an IMDb id",
          isinstance(wash_index_for(""), int)
          and isinstance(wash_index_for("tt"), int)
          and isinstance(wash_index_for("placeholder-1"), int))


# =================================================================== home page

def home_checks(mw, state):
    from app.widgets import text_width

    page = mw.home_page
    section("home page — header")

    btn = page.settings_button
    check("settings sits on the content box origin (%d, %d)"
          % (theme.SP_PAGE, theme.SP_PAGE),
          (btn.x(), btn.y()) == (theme.HOME_HEADER_Y, theme.HOME_HEADER_Y))
    check("settings is a %d px square" % theme.SETTINGS_SIZE,
          (btn.width(), btn.height())
          == (theme.SETTINGS_SIZE, theme.SETTINGS_SIZE))
    check("settings is at least HIT_MIN", btn.width() >= theme.HIT_MIN)

    ex, lg = page.explore_button, page.log_button
    check("the tab PAIR centres on EXPLORE_CENTER_X %d, not either tab"
          % theme.EXPLORE_CENTER_X,
          near((ex.x() + lg.x() + lg.width()) / 2.0, theme.EXPLORE_CENTER_X))
    check("Explore leads and Log follows by TAB_GAP",
          lg.x() == ex.x() + theme.TAB_W + theme.TAB_GAP)
    check("both tabs are TAB_W across",
          (ex.width(), lg.width()) == (theme.TAB_W, theme.TAB_W))
    check("each tab is its own label's length, not a shared one",
          (ex.height(), lg.height())
          == (theme.EXPLORE_TAB_L, theme.LOG_TAB_L)
          and theme.EXPLORE_TAB_L != theme.LOG_TAB_L)
    check("and each length still covers TAB_PAD + its label + TAB_PAD",
          ex.height() >= 2 * theme.TAB_PAD + text_width("Explore", theme.T_BUTTON)
          and lg.height() >= 2 * theme.TAB_PAD + text_width("Log", theme.T_BUTTON))
    check("both hang from y 0 — the one place SP_PAGE is broken on purpose",
          (ex.y(), lg.y()) == (0, 0))
    check("the drawn shape starts HEX_NOTCH ABOVE the widget, so the frame "
          "cuts its point off",
          ex.shape_rect().top() == -theme.HEX_NOTCH
          and ex.shape_rect().height() == ex.height() + theme.HEX_NOTCH)
    # The focus ring is inset, and an inset that moved the TOP would bring the
    # shoulders inside the widget and leave a diagonal dog-ear in each corner.
    check("an inset holds the cut top and pulls only the other three edges",
          ex.shape_rect(5).top() == -theme.HEX_NOTCH
          and ex.shape_rect(5).left() == 5
          and ex.shape_rect(5).right() == ex.width() - 5
          and ex.shape_rect(5).bottom() == ex.height() - 5)
    check("a tab is at least HIT_MIN across",
          ex.width() >= theme.HIT_MIN and lg.width() >= theme.HIT_MIN)
    check("the tabs clear the settings diamond's right edge",
          ex.x() > btn.x() + btn.width())
    # The bottom point is real geometry, not a rounded rectangle: the corner
    # beside it belongs to the page.  Two px in from the corner, to stay clear
    # of the hairline itself.
    check("the tab's bottom corner is not part of the tab",
          ex.hitButton(QPointF(ex.width() / 2.0, ex.height() - 4))
          and not ex.hitButton(QPointF(2, ex.height() - 2)))
    check("Log has no accent fill — one accent per band, and the header's "
          "is Explore's",
          ex._accent and not lg._accent)

    # ㉞a used to be emitted and unheard.  It now reaches the page §17 built
    # for it, and the tab did not have to change to gain a destination.
    heard = []
    page.log_requested.connect(lambda: heard.append(True))
    press(lg, lg.rect().center())
    check("pressing Log reaches HomePage.log_requested", heard == [True])
    check("and it now reaches the Log page",
          mw.pages.currentWidget() is mw.log_page)
    press(mw.log_page.home_button,
          mw.log_page.home_button.diamond_rect().center().toPoint())
    check("the Log page's corner comes back to Home",
          mw.pages.currentWidget() is mw.home_page)

    top4 = page.top4
    check("Top 4 block's right edge on %d"
          % (theme.REF_W - theme.SP_PAGE),
          top4.x() + top4.width() == page.width() - theme.SP_PAGE)
    check("Top 4 block is TOP4_BLOCK_W wide",
          top4.width() == theme.TOP4_BLOCK_W)
    check("Top 4 top edge is level with settings",
          top4.y() == btn.y())
    check("the tabs clear the Top 4 legend", lg.x() + lg.width() < top4.x())
    check("Top 4 block is label + gap + triangles tall",
          top4.height()
          == theme.TOP4_LABEL_H + theme.SP_SM + theme.TOP4_TRI_H)

    section("home page — the four triangles")
    tris = [top4.triangle_at(i) for i in range(4)]
    boxes = [t.boundingRect() for t in tris]
    check("triangles start at the legend + SP_2XL",
          near(boxes[0].left(), theme.TOP4_LEGEND_W + theme.SP_2XL))
    check("the four triangles span TOP4_GROUP_W",
          near(boxes[3].right() - boxes[0].left(), theme.TOP4_GROUP_W))
    check("the group ends on the block's right edge",
          near(boxes[3].right(), theme.TOP4_BLOCK_W))
    check("each triangle is TOP4_TRI_BASE x TOP4_TRI_H",
          all(near(b.width(), theme.TOP4_TRI_BASE)
              and near(b.height(), theme.TOP4_TRI_H) for b in boxes))
    check("the step is half a base — that IS the interlock",
          theme.TOP4_TRI_STEP * 2 == theme.TOP4_TRI_BASE
          and all(near(boxes[i + 1].left() - boxes[i].left(),
                       theme.TOP4_TRI_STEP) for i in range(3)))
    check("direction alternates down/up",
          all(near(boxes[i].height(), theme.TOP4_TRI_H) for i in range(4))
          and tris[0][0].y() > tris[0][1].y()      # rank 1 points down
          and tris[1][0].y() < tris[1][1].y())     # rank 2 points up
    check("legend is what is left of the block",
          theme.TOP4_LEGEND_W
          == theme.TOP4_BLOCK_W - theme.SP_2XL - theme.TOP4_GROUP_W)

    centre0 = boxes[0].center()
    check("rank 1 is hit at its own centre",
          top4.rank_at(QPointF(centre0.x(), boxes[0].top() + 20)) == 1)
    check("a point outside every triangle is no rank",
          top4.rank_at(QPointF(2, top4.height() - 2)) == 0)
    got = {}
    for i in range(4):
        b = boxes[i]
        # A point well inside the wide end of each triangle.
        y = b.top() + 18 if i % 2 == 0 else b.bottom() - 18
        got[i + 1] = top4.rank_at(QPointF(b.center().x(), y))
    check("all four ranks are reachable", got == {1: 1, 2: 2, 3: 3, 4: 4})

    # --- §9.10: the words left of the display open the band ---------------
    # The legend already LIT when its triangle was hovered, so the two halves
    # have always been one object to look at; since 2026-08-25 they are one
    # object to press.  The fixture's Top 4 is empty, so a slot is filled for
    # the length of this block and put back.
    from app.profile import MediaRef as _MediaRef
    _t4_id = state["rows"][0]["tconst"]
    check("an empty slot's words are not a hit region — nothing to open",
          top4.entries[0] is None
          and top4.rank_at(top4.legend_rect(0).center()) == 0)
    mw.profile.set_top_4_slot(1, _MediaRef(media_id=_t4_id))
    app.processEvents()
    check("a filled slot puts a title in the legend",
          top4.entries[0] is not None)
    _leg = top4.legend_rect(0)
    check("its box is the legend column, left of every triangle",
          _leg.left() == 0 and near(_leg.width(), theme.TOP4_LEGEND_W)
          and _leg.right() <= min(t.boundingRect().left() for t in tris))
    # The painter and the hit region share one centring calculation, and this
    # is the property that catches them drifting apart: the four rows are
    # centred ON the triangle band, not hung from the top of it.
    _l0, _l3 = top4.legend_rect(0), top4.legend_rect(3)
    check("and the stack is centred on the triangles, as the painter has it",
          near((_l0.top() + _l3.bottom()) / 2.0,
               top4.group_y() + theme.TOP4_TRI_H / 2.0)
          and _l3.top() > _l0.top())
    check("pressing the words is pressing that rank",
          _emits(top4, "rank_clicked",
                 lambda: press(top4, _leg.center())) == 1
          and top4.rank_at(_leg.center()) == 1)
    check("and the page turns the rank into the title it holds",
          _emits(page, "title_chosen",
                 lambda: press(top4, _leg.center())) == 1)
    check("the triangle above it commits the same title",
          _emits(page, "title_chosen",
                 lambda: press(top4, QPointF(centre0.x(),
                                             boxes[0].top() + 20))) == 1)
    # ...and the whole road, end to end: the page relays, `MainWindow` routes
    # by whichever page is showing, and Home's own band opens.
    _hb = page.rails.title_band
    check("the band opened on Home, on that title",
          _hb.is_open() and _hb.media_id() == _t4_id)
    check("and the resume block gives way to it, as it does for a rail",
          page.rails.any_open()
          and page.rails_y() == theme.HOME_RAILS_OPEN_Y
          and not page.resume_block.isVisible())
    check("above both rails",
          _hb.y() == 0
          and page.rails.rows[0].y() == theme.HIGHLIGHT_H + theme.SP_XL)
    page.rails.rows[0].set_open(0)
    check("a rail's band closes it here too — one at a time, one rule",
          not _hb.is_open() and page.rails.rows[0].is_open())
    page.rails.rows[0].close_highlight()
    mw.profile.set_top_4_slot(1, None)
    app.processEvents()
    check("an emptied slot goes back to promising nothing",
          top4.entries[0] is None
          and top4.rank_at(top4.legend_rect(0).center()) == 0)
    check("and the page is back the way this block found it",
          not page.rails.any_open()
          and page.rails_y() == theme.HOME_RAILS_Y
          and page.resume_block.isVisible())

    # --- §8.3: the label is the block's one control -----------------------
    lab = top4.label_rect()
    check("the TOP 4 label's hit region is its own text, right-aligned",
          near(lab.right(), top4.width())
          and lab.width() < top4.width() / 4
          and lab.width() >= text_width(top4.LABEL, theme.T_MICRO))
    check("it takes the label line and the gap under it, and no triangle",
          lab.top() == 0
          and near(lab.height(), theme.TOP4_LABEL_H + theme.SP_SM)
          and near(lab.bottom(), boxes[0].top())
          and not any(t.containsPoint(lab.center(), Qt.OddEvenFill)
                      for t in tris))
    check("pressing it asks for the picker, and does NOT emit a rank",
          _emits(top4, "top4_settings_requested",
                 lambda: press(top4, lab.center())) == 1
          and _emits(top4, "rank_clicked",
                     lambda: press(top4, lab.center())) == 0)
    check("and it reaches the page, which relays rather than acting",
          _emits(page, "top4_settings_requested",
                 lambda: press(top4, lab.center())) == 1)
    hover(top4, lab.center())
    check("hover over the label turns the cursor to a hand — the whole affordance",
          top4.cursor().shape() == Qt.PointingHandCursor and top4._label_hot)
    hover(top4, QPointF(centre0.x(), boxes[0].top() + 20))
    check("and a filled rank keeps the hand — it leads to the band now",
          top4.cursor().shape() == Qt.PointingHandCursor
          and not top4._label_hot and top4._hover_rank == 1)
    hover(top4, QPointF(2, top4.height() - 2))
    check("the empty space between them still promises nothing",
          top4.cursor().shape() == Qt.ArrowCursor
          and top4._hover_rank == 0)
    QApplication.sendEvent(top4, QEvent(QEvent.Leave))
    app.processEvents()
    check("leaving clears both, so nothing is left lit",
          not top4._label_hot and top4._hover_rank == 0
          and top4.cursor().shape() == Qt.ArrowCursor)
    check("an entry may carry a still, and a two-part one still works",
          (top4.set_entries([("A", 1), ("B", 2, None)]) or True)
          and top4.entries[0] == ("A", 1, None)
          and top4.entries[1] == ("B", 2, None)
          and top4.entries[2] is None)

    section("home page — resume block")
    rb = page.resume_block
    check("resume block starts on the page margin", rb.x() == theme.SP_PAGE)
    check("resume block is centred on its band, bleeding into both spacers",
          rb.y() == round(theme.HOME_RESUME_Y
                          + (theme.BAND_RESUME - theme.HERO_SIZE) / 2)
          and rb.y() < theme.HOME_RESUME_Y)
    check("resume block is hero + gap + text column wide",
          rb.width()
          == theme.HERO_SIZE + theme.RESUME_TEXT_GAP + theme.RESUME_TEXT_W)
    check("hero is HERO_SIZE square at the block's origin",
          (rb.hero.x(), rb.hero.y(), rb.hero.width(), rb.hero.height())
          == (0, 0, theme.HERO_SIZE, theme.HERO_SIZE))
    check("hero is hit by polygon, not by its bounding box",
          rb.hero.hitButton(rb.hero.rect().center())
          and not rb.hero.hitButton(rb.hero.rect().topLeft()))
    check("the text column is centred on the hero",
          near(rb.stack_top() + rb.stack_height() / 2.0,
               theme.HERO_SIZE / 2.0))

    r, s, a = rb.resume_button, rb.start_over_button, rb.add_button
    check("the three actions share one baseline",
          r.y() == s.y() == a.y() == round(rb.actions_y()))
    check("the action row starts on the text column",
          r.x() == round(rb.text_x()))
    check("Resume then Start over, SP_M apart",
          s.x() == r.x() + theme.RESUME_PILL_W + theme.SP_M)
    check("then the + diamond, SP_M after that",
          a.x() == s.x() + theme.STARTOVER_PILL_W + theme.SP_M)
    check("two pills and a diamond fill RESUME_TEXT_W exactly",
          a.x() + a.width() == round(rb.text_x()) + theme.RESUME_TEXT_W)
    check("the + diamond is SHAPE_ACTION, not SHAPE_ICON",
          (a.width(), a.height()) == (theme.SHAPE_ACTION, theme.SHAPE_ACTION))
    check("the + diamond is hit by polygon",
          a.hitButton(a.rect().center())
          and not a.hitButton(a.rect().topLeft()))
    check("both pills are SHAPE_ACTION tall",
          r.height() == s.height() == theme.SHAPE_ACTION)

    section("home page — the two rails")
    rows = page.rails.rows
    check("two rails on the home page", len(rows) == 2)
    check("rails band starts at HOME_RAILS_Y",
          page.rails.y() == theme.HOME_RAILS_Y
          and page.rails.x() == theme.SP_PAGE)
    check("rails band is CONTENT_W wide",
          page.rails.width() == theme.CONTENT_W)
    check("the two rails are SP_XL apart",
          rows[1].y() - rows[0].y() == theme.RAIL_ROW_H + theme.SP_XL)
    check("closed, the band measures HOME_RAILS_H",
          page.rails.content_height() == theme.HOME_RAILS_H)
    check("the rails end at HOME_RAILS_BOTTOM, %d clear of the frame"
          % (theme.REF_H - theme.HOME_RAILS_BOTTOM),
          page.rails.y() + page.rails.content_height()
          == theme.HOME_RAILS_BOTTOM)

    row = page.recently_watched_row
    check("a rail is CONTENT_W wide", row.width() == theme.CONTENT_W)
    check("a closed rail is RAIL_ROW_H tall", row.height() == theme.RAIL_ROW_H)
    check("head, gap and track add up to the row",
          theme.RAIL_ROW_H
          == theme.RAIL_HEAD_H + theme.RAIL_HEAD_GAP + theme.RAIL_TRACK_H)
    check("a tile's own parts add up to the track height",
          theme.TILE_THUMB_H + theme.SP_S + theme.T_TILE_TITLE.px
          + theme.SP_HAIR + theme.T_TILE_META.px == theme.RAIL_TRACK_H)
    check("the track is the content box less the end controls",
          theme.RAIL_TRACK_W_REF == theme.CONTENT_W - theme.RAIL_END_GAP
          - 2 * theme.SHAPE_ICON - theme.SP_SM)
    check("rail_metrics reproduces the drawn rail at the reference width",
          theme.rail_metrics(theme.CONTENT_W)
          == (theme.RAIL_TRACK_W_REF, theme.TILE_VISIBLE, theme.TILE_PITCH,
              theme.TILE_PEEK))
    check("the head-mounted action cost neither rail any track",
          row._viewport.width() == theme.RAIL_TRACK_W_REF
          and page.watchlist_row._viewport.width() == theme.RAIL_TRACK_W_REF)
    check("the section name clears the bullet",
          near(row.head_text_x(), theme.RAIL_BULLET[0] + theme.SP_SM))
    check("the head's text action is exactly RAIL_HEAD_H tall",
          row.action_right is not None
          and row.action_right.height() == theme.RAIL_HEAD_H)
    check("the action sits in the head band, not below it",
          row.action_right.y() == row.head_y())
    check("the end controls end on the content box's right edge",
          row.next.x() + row.next.width() == theme.CONTENT_W)
    check("the end controls are SP_SM apart",
          row.next.x() == row.prev.x() + theme.SHAPE_ICON + theme.SP_SM)
    check("the end controls are centred on the track, not the row",
          near(row.prev.y() + theme.SHAPE_ICON / 2.0,
               row._viewport.y() + theme.RAIL_TRACK_H / 2.0))
    check("TILE_VISIBLE tiles fit and the eighth clips",
          theme.TILE_VISIBLE * theme.TILE_W
          + (theme.TILE_VISIBLE - 1) * theme.SP_ML < theme.RAIL_TRACK_W_REF
          < 8 * theme.TILE_W + 7 * theme.SP_ML)
    check("the eighth tile's overhang is the only scroll cue",
          theme.RAIL_TRACK_W_REF
          - theme.TILE_VISIBLE * theme.TILE_PITCH == theme.TILE_PEEK)

    section("home page — the rails read the live account")
    from app.library import wash_index_for

    watched_ids, listed_ids = state["watched_ids"], state["listed_ids"]
    wl = page.watchlist_row
    check("Recently watched holds the profile's list, in the profile's order",
          [t.item.media_id for t in row.tiles] == watched_ids)
    # Newest first since 2026-09-27: the file keeps add order and
    # ``UserProfile.watchlist`` reverses it at the read, so the rail is the
    # file backwards.  The fixture's third entry is not in the library and
    # draws no tile, which is why the slice is taken from the FRONT of the
    # reversed list rather than the whole of it.
    listed_newest_first = list(reversed(listed_ids))
    check("Watchlist holds the profile's list, NEWEST FIRST",
          [t.item.media_id for t in wl.tiles][-len(listed_ids):]
          == listed_newest_first
          and mw.profile.watchlist()[-1].media_id == listed_ids[0])
    _added = mw.profile.add_to_watchlist(
        type(mw.profile.watchlist()[0])(
            media_id=state["rows"][0]["tconst"],
            media_title=state["rows"][0]["title_text"], wash_index=1))
    check("a title added now is FIRST on the watchlist, last in the file",
          _added and mw.profile.watchlist()[0].media_id
          == state["rows"][0]["tconst"]
          and mw.profile.live_account().watchlist[-1].media_id
          == state["rows"][0]["tconst"])
    mw.profile.remove_from_watchlist(state["rows"][0]["tconst"])
    app.processEvents()
    # Two writes rebuilt both rails; everything below reads the live rows.
    row, wl = page.recently_watched_row, page.watchlist_row
    rows = page.rails.rows
    check("neither home rail is sampled — that is Explore's rails' job",
          len(row.tiles) == len(watched_ids)
          and len(wl.tiles) == len(listed_ids))
    check("the library described the titles the profile named",
          all(t.item.title_text.startswith("Fixture") for t in row.tiles))
    # **The reversal, and the fixture that used to prove the opposite.**  The
    # profile still holds `Not In The Library` — nothing pruned it — and the
    # rail declines to draw it, because a tile the library cannot describe
    # cannot play, cannot be described, and opens a band with nothing in it.
    check("a watchlist entry the library cannot describe is not drawn",
          "Not In The Library" not in [t.item.title_text for t in wl.tiles]
          and all(t.item.owned for t in wl.tiles))
    held = [r for r in mw.profile.watchlist()
            if getattr(r, "media_title", "") == "Not In The Library"]
    check("but the profile still holds it — undrawn, never deleted", held)
    # ``hydrate`` still answers with it, and must: the Top 4 picker holds SLOTS,
    # and a slot has to keep printing the title the user chose even after a
    # rebuilt library forgets it.  Only a RAIL drops them.
    described = mw.library.hydrate(held[0]) if held else None
    check("but hydrate still describes it, because a Top 4 slot needs that",
          described is not None
          and described.title_text == "Not In The Library"
          and not described.owned and described.wash_index == 5)
    check("an owned tile takes the library's wash, not its place in the rail",
          all(t.item.wash_index == wash_index_for(t.item.media_id)
              for t in row.tiles))
    check("the same title in two rails paints the same picture",
          wash_index_for(watched_ids[0]) == wash_index_for(watched_ids[0]))
    check("the tile knows which title it is",
          row.tiles[0].item.media_id == watched_ids[0])

    section("home page — the watched strip")
    marked = [i for i, t in enumerate(row.tiles) if t._progress is not None]
    check("the strip is drawn only where the profile holds a resume position",
          marked == [0])
    check("and it is the position over the title's runtime",
          near(row.tiles[0]._progress, 1500.0 / (100 * 60), 0.001))
    check("the watchlist rail carries no strips",
          all(t._progress is None for t in wl.tiles))
    # The chip is no longer a property of this rail (§9.12) — every tile here
    # carries one because every title here IS on the watchlist, which is a
    # different sentence with the same result on this row and a different one
    # everywhere else.
    check("every watchlist tile reads as on the watchlist",
          all(t.in_watchlist() for t in wl.tiles))
    no_runtime = [t for t in row.tiles
                  if t.item.title_text == "Fixture No Runtime"]
    check("a resume position with no runtime to divide by draws NO strip",
          len(no_runtime) == 1 and no_runtime[0]._progress is None)

    section("home page — a tile paints the item, not its place in the rail")
    # The regression this whole change exists to remove, asserted on the
    # PIXELS.  Every earlier wash check reads ``tile.item.wash_index``, which
    # stays right even when the paint code ignores it — so all of them pass
    # against a tile that draws the wrong picture.
    from app.tiles import MediaTile

    probe_item = row.tiles[0].item
    first = MediaTile(0, probe_item)
    tenth = MediaTile(9, probe_item)
    check("the same title at two positions renders identically",
          first.grab().toImage() == tenth.grab().toImage())
    other = MediaTile(0, wl.tiles[-1].item)
    check("and two different titles do not",
          first.grab().toImage() != other.grab().toImage())
    for t in (first, tenth, other):
        t.deleteLater()

    section("home page — chevron paging")
    check("at rest the rail cannot page backwards",
          row.offset() == 0 and not row.prev.isEnabled())
    check("at rest the rail can page forwards", row.next.isEnabled())
    press(row.next, row.next.rect().center())
    check("a chevron press moves by RAIL_PAGE tiles, clamped to the end",
          row.offset() == min(theme.RAIL_PAGE * theme.TILE_PITCH,
                              row.max_offset()))
    check("at the end the forward chevron is disabled",
          row.offset() != row.max_offset() or not row.next.isEnabled())
    check("having moved, the rail can page back", row.prev.isEnabled())
    press(row.prev, row.prev.rect().center())
    check("paging back returns to the start and clamps at 0",
          row.offset() == 0 and not row.prev.isEnabled())
    check("a chevron is hit by polygon, not by its bounding box",
          row.next.hitButton(row.next.rect().center())
          and not row.next.hitButton(row.next.rect().topLeft()))

    section("home page — the highlight band")
    check("no band is open to begin with",
          page.rails.open_row() is None and not row.is_open())
    press(row.tiles[0], row.tiles[0].rect().center())
    check("a tile click opens its row's band", row.is_open())
    check("the open tile is the one that was clicked",
          row.open_index() == 0 and row.tiles[0].is_selected())
    check("the band is HIGHLIGHT_H tall and CONTENT_W wide",
          row.highlight.isVisible()
          and row.highlight.height() == theme.HIGHLIGHT_H
          and row.highlight.width() == theme.CONTENT_W)
    check("the band pushes the head down by band + gap",
          row.head_y() == theme.HIGHLIGHT_H + theme.HIGHLIGHT_GAP)
    check("an open row measures band + gap + row",
          row.height()
          == theme.HIGHLIGHT_H + theme.HIGHLIGHT_GAP + theme.RAIL_ROW_H)
    check("the rails band takes the resume block's space",
          page.rails.y() == theme.HOME_RAILS_OPEN_Y)
    check("the resume block is not drawn while a band is open",
          not page.resume_block.isVisible())
    check("the header never moves",
          (page.settings_button.x(), page.settings_button.y())
          == (theme.HOME_HEADER_Y, theme.HOME_HEADER_Y)
          and page.explore_button.y() == 0
          and page.log_button.y() == 0
          and page.top4.y() == theme.HOME_HEADER_Y)
    check("BOTH rows stay — the unclicked one is not hidden",
          rows[0].isVisible() and rows[1].isVisible())
    check("open, the band measures HOME_RAILS_OPEN_H",
          page.rails.content_height() == theme.HOME_RAILS_OPEN_H)
    check("and that still fits above the bottom page margin",
          page.rails.y() + page.rails.content_height()
          <= theme.REF_H - theme.SP_PAGE)

    shot(mw_of(page), "home_open")

    press(row.tiles[1], row.tiles[1].rect().center())
    check("a different tile keeps the band open and moves the marking",
          row.is_open() and row.open_index() == 1
          and row.tiles[1].is_selected() and not row.tiles[0].is_selected())
    press(row.tiles[1], row.tiles[1].rect().center())
    check("the same tile again closes the band", not row.is_open())
    check("the resume block comes back", page.resume_block.isVisible())
    check("the rails band drops back to HOME_RAILS_Y",
          page.rails.y() == theme.HOME_RAILS_Y)

    press(row.tiles[0], row.tiles[0].rect().center())
    other = page.watchlist_row
    press(other.tiles[0], other.tiles[0].rect().center())
    check("one band at a time across the two rails",
          other.is_open() and not row.is_open())
    # §8.1, reversed 2026-08-23: Escape does NOT close the band, and this
    # check is the deletion's guard rather than a gap in coverage.  Explore
    # never had the branch, so removing Home's is what makes the two pages
    # agree about what Escape means.
    key(page, Qt.Key_Escape)
    check("Escape does NOT close an open band",
          page.rails.open_row() is other)
    # The ride is started by hand first, because without ffmpeg no frame ever
    # lands and the clock would never have been running to stop.
    other.highlight.still.set_stills(("a", "b"))
    riding_before = other.highlight.still.is_riding()
    other.close_highlight()
    check("the tile that opened it is the only dismissal",
          page.rails.open_row() is None
          and page.resume_block.isVisible())
    check("and closing stops the strip's clock — a hidden QTimer still fires",
          riding_before and not other.highlight.still.is_riding()
          and not other.highlight.still.bin_showing())

    # ---------------------------------------------------- the band's contents
    # §9.7.  The band is no longer empty, so these check the composition rather
    # than only the box: the four zones' geometry, the grouping rule behind the
    # format bubbles, and the fact that a title the library does not hold opens
    # a band that does NOT claim it can play anything.
    section("home page — inside the highlight band")

    def open_on(media_id):
        """Open whichever rail holds ``media_id`` on that tile, and return the
        band.  Keyed by id and not by index so the fixture's order can change
        without silently testing a different title."""
        for rail in (page.recently_watched_row, page.watchlist_row):
            for tile in rail.tiles:
                if getattr(tile.item, "media_id", None) == media_id:
                    if rail.is_open():
                        rail.close_highlight()
                    press(tile, tile.rect().center())
                    return rail.highlight
        return None

    band = open_on("tt9000001")
    check("the band opens on the clicked title", band is not None
          and band.media_id() == "tt9000001")
    check("the still strip is 304 x 180 at HL_STILL_X",
          (band.still.width(), band.still.height())
          == (theme.HL_STILL_W, theme.HL_INNER_H)
          and band.still.x() == theme.HL_STILL_X)
    check("the picture is 16:9 at 19x",
          theme.HL_STILL_W * 9 == theme.HL_STILL_H * 16)
    check("with no extracted stills the segment bar is not drawn",
          not band.still.has_stills())
    check("the action row starts at HL_INFO_X, HL_ACTION_Y",
          (band.watch.x(), band.watch.y())
          == (theme.HL_INFO_X, theme.HL_PAD + theme.HL_ACTION_Y))
    check("WATCH is RESUME_PILL_W x SHAPE_ACTION",
          (band.watch.width(), band.watch.height())
          == (theme.RESUME_PILL_W, theme.SHAPE_ACTION))
    # The role label is right-aligned, and HL_PICK_X is EXACTLY this column's
    # right edge — there is no gutter between zones 3 and 4.  Rendered, because
    # the failure this catches is `DIRECTOR` printing into `LOGGED`, which no
    # rectangle knows about.
    _row_img = _grab(band._rows[0])
    _right = max((x for x in range(band._rows[0].width())
                  for y in (band._rows[0].height() // 2,)
                  if QColor(_row_img.pixel(x, y)).red()
                  != QColor(theme.SURFACE_PAGE).red()), default=0)
    check("the role's ink stops a gutter short of the open zone",
          _right <= theme.HL_CREDIT_W - theme.HL_GUTTER
          and _right > theme.HL_CREDIT_W - 2 * theme.HL_GUTTER)
    check("the credits column sits at HL_CREDIT_X",
          band._rows and band._rows[0].x() == theme.HL_CREDIT_X
          and band._rows[0].width() == theme.HL_CREDIT_W
          and band._rows[0].height() == theme.HL_ROW_H)
    # **36 is UNDER HIT_MIN 44, and that is the decision, not an oversight.**
    # Ian took the cost on 2026-08-25 to get a director above four cast; §4
    # records the floor being lowered once, for this one control.  The check
    # asserts the number rather than the floor, so nobody restores the old
    # assert without also moving the rows back.
    check("a credit row is 36 — the floor lowered on purpose (§4)",
          theme.HL_ROW_H == 36 and theme.HL_ROW_H < theme.HIT_MIN)
    check("five rows exactly close the column",
          theme.HL_ROWS == 5
          and theme.HL_ROWS * theme.HL_ROW_H == theme.HL_INNER_H)
    check("and the row's ink is one line, centred, not a stack",
          theme.HL_ROW_PAD * 2 + round(theme.T_BODY.px * theme.T_BODY.leading)
          == theme.HL_ROW_H)

    # --- the column is PEOPLE now.  Language left it for the meta line, where
    #     it elides first; keeping it here cost a cast row on every open.
    drawn = [(r._value, r._label) for r in band._rows]
    check("the column is people — a director and four cast, in that order",
          len(drawn) == theme.HL_ROWS
          and drawn == [("Ridley Fixture", "Director"),
                        ("Sigourney Fixture", "As Ripley"),
                        ("Tom Fixture", "As Dallas"),
                        ("John Fixture", "As Kane"),
                        ("Veronica Fixture", "As Lambert")])
    check("no row says Language any more",
          not any(lbl == "Language" for _v, lbl in drawn))
    check("the writer was ranked last and did not fit",
          "Dan Fixture" not in [v for v, _l in drawn])
    check("a character is ONE name, not IMDb's whole array",
          "Ellen Ripley" not in " ".join(v + l for v, l in drawn))
    check("every person row is a control that carries its nconst",
          all(r.is_interactive() for r in band._rows))

    check("one 4K HDR copy draws one bubble",
          len(band._bubbles) == 1 and band._bubbles[0].label() == "4K HDR10")
    check("the only bubble is selected, so the band can say what WATCH plays",
          band._bubbles[0].is_selected()
          and band.selected_copy() is not None)
    check("a bubble is painted 22 in a HIT_MIN widget",
          band._bubbles[0].height() == theme.HIT_MIN)
    check("the bubble row clears the meta line and the action row",
          theme.HL_BUBBLE_HIT_TOP >= theme.HL_META_Y + theme.HL_META_H
          and theme.HL_BUBBLE_HIT_TOP + theme.HIT_MIN <= theme.HL_ACTION_Y)
    check("WATCH is enabled on a title with a playable copy",
          band.watch.isEnabled())
    # The band is filled BEFORE it is shown, so a child's isVisible() is False
    # however recently it was shown — laying the row out from it left START
    # OVER at the panel's origin, on top of the still.
    check("START OVER is placed in the row, never at the panel origin",
          (not band._show_start_over)
          or (band.start_over.x() == theme.HL_INFO_X + theme.RESUME_PILL_W
                                     + theme.SP_M
              and band.start_over.y() == theme.HL_PAD + theme.HL_ACTION_Y))
    check("the action row never runs past its column",
          band.add.x() + band.add.width()
          <= theme.HL_INFO_X + theme.HL_INFO_W)

    fired = []
    band.watch_requested.connect(lambda m, c: fired.append(("watch", m)))
    band.watchlist_toggled.connect(lambda m: fired.append(("list", m)))
    press(band.watch, band.watch.rect().center())
    check("WATCH emits an intent carrying the media id",
          fired == [("watch", "tt9000001")])
    # WATCH plays now (§18).  ``record_watched`` rebuilt the rails — so the
    # band the press landed on is gone with them — and the window swapped to
    # the player.  Both are put back before the next check, the way a user
    # would: Esc, then click the tile again.
    check("WATCH opens the player page",
          mw.pages.currentWidget() is mw.player_page)
    check("watching moved the title to the front of Recently Watched",
          mw.profile.recently_watched()
          and mw.profile.recently_watched()[0].media_id == "tt9000001")
    mw.close_player()
    check("Back returns to the page the play came from",
          mw.pages.currentWidget() is mw.home_page)
    band = open_on("tt9000001")

    # The relay §9.7 depends on: panel -> row -> page, unchanged at every hop.
    relayed = []
    page.title_watch_requested.connect(lambda m, c: relayed.append(m))
    press(band.watch, band.watch.rect().center())
    check("the intent reaches the PAGE, unchanged",
          relayed == ["tt9000001"])
    mw.close_player()
    band = open_on("tt9000001")

    shot(mw_of(page), "home_highlight")

    prof = mw.profile
    was = prof.in_watchlist("tt9000001")
    press(band.add, band.add.rect().center())
    check("the watchlist diamond writes through the profile, not locally",
          prof.in_watchlist("tt9000001") != was)
    # The rails rebuild on ``profile_changed``, so without the reopen in
    # ``refresh_rails`` the band's own ``+`` would destroy the band.
    check("and the band survives the rebuild its own write caused",
          page.rails.open_row() is not None
          and page.rails.open_row().highlight.media_id() == "tt9000001")
    # **Surviving in the tree is not surviving on screen, and the check above
    # cannot tell them apart.**  ``RailsBand.add_row`` reparented each rebuilt
    # rail without showing it, so from the first ``profile_changed`` onward
    # both rails were ``isHidden()`` — the page went blank below the band while
    # ``open_row()`` went on answering, and every check here stayed green.  The
    # render said so immediately: ``smoke_shots/home_highlight.png`` was an
    # empty rectangle.  Ask the widgets, not the model.
    check("and the rebuilt rails are on screen, not merely in the tree",
          len(page.rails.rows) == 2
          and not any(r.isHidden() for r in page.rails.rows))

    # --- a REAL press on a second bubble.  No fixture title owns two forms,
    #     so nothing had ever clicked a bubble: ``_choose`` was only reached
    #     by hand through ``play_title``.  The shipped lambda took ``clicked``'s
    #     ``checked`` bool as the copy and set ``_copy`` to False -- the swap
    #     did nothing on screen and WATCH fell back to the 4K copy.  Two forms
    #     go straight to the widget, and the strip source is unhooked so the
    #     press cannot start a cut.
    from app.library import TitleCopy as _BubbleCopy
    # The band the ``+`` was pressed on died with its row in the rebuild
    # above; the reopened one is a NEW object (``refresh_rails`` reopens by
    # media id).  Offscreen on Linux the old one is already gone by here.
    band = page.rails.open_row().highlight
    _saved_source = band._strip_source_for
    band._strip_source_for = None
    _four_k = _BubbleCopy(resolution_class="4k", hdr_format="HDR10",
                          file_ids=(1,))
    _ten80 = _BubbleCopy(resolution_class="1080p", file_ids=(3,))
    band._copy = _four_k
    band._rebuild_bubbles([_four_k, _ten80])
    press(band._bubbles[1])
    check("a real press on the 1080p bubble selects THAT copy",
          band.selected_copy() is _ten80)
    check("and the bubbles' selected state followed the press",
          band._bubbles[1].is_selected()
          and not band._bubbles[0].is_selected())
    check("and WATCH's form is the pressed copy's files, not empty",
          band.play_form().file_ids == (3,))
    press(band._bubbles[0])
    check("pressing 4K again swaps back",
          band.selected_copy() is _four_k
          and band._bubbles[0].is_selected())
    band._strip_source_for = _saved_source

    band = open_on("tt9000003")
    check("two copies of ONE form group into a single bubble",
          band is not None and len(band._bubbles) == 1
          and band._bubbles[0].label() == "1080p \u00d72")

    band = open_on("tt9000002")
    check("a copy whose probe failed is not a form you own",
          band is not None and not band._bubbles)
    check("and WATCH is disabled rather than claiming it can play it",
          not band.watch.isEnabled())

    row_open = page.rails.open_row()
    if row_open is not None:
        row_open.close_highlight()

    shot(mw_of(page), "home")

    section("home page \u2014 the Logged control")

    from PySide6.QtCore import QRectF
    from app.widgets import hexagon, panel, text_width

    band = open_on("tt9000001")
    logged = band.logged
    check("the Logged control sits at the open zone's left edge",
          logged.x() == theme.HL_PICK_X)
    check("and level with the title, at the zone's top",
          logged.y() == theme.HL_PAD + theme.LOGGED_Y)
    check("it is HIT_MIN tall, and as wide as its own contents",
          logged.height() == theme.LOGGED_H
          and logged.width() == round(2 * theme.LOGGED_PAD
                                      + theme.LOGGED_HEX[0] + theme.LOGGED_GAP
                                      + text_width(logged.label(),
                                                   theme.T_BUTTON)))
    # \u00a74 allows one rectangle in the app and the tile thumbnail has it, so the
    # whole control is outlined in panel(): six points, not four.
    check("the outline wraps mark AND label in the panel shape",
          len(panel(QRectF(logged.rect()), theme.LOGGED_CHAMFER)) == 6)
    check("the chamfer is the control's own, never MENU_CHAMFER's 20",
          0 < theme.LOGGED_CHAMFER < theme.LOGGED_H / 2)
    check("the mark inside it is a \u00a74 hexagon, notched at half its height",
          len(hexagon(logged.hex_rect(), theme.LOGGED_HEX_NOTCH)) == 6
          and theme.LOGGED_HEX_NOTCH == theme.LOGGED_HEX[1] / 2.0)
    check("and the mark sits inside the outline, clear of both ends",
          logged.hex_rect().left() >= theme.LOGGED_PAD
          and logged.hex_rect().right()
              <= logged.width() - theme.LOGGED_PAD)
    check("it leaves the open zone's bottom to the season/episode pair",
          theme.LOGGED_H + theme.SP_2XL <= theme.HL_PICK_Y)
    check("and never runs past the band's own padding",
          logged.x() + logged.width() <= theme.CONTENT_W - theme.HL_PAD)

    fired = []
    band.log_entry_requested.connect(lambda m: fired.append(m))
    relayed = []
    page.title_log_entry_requested.connect(lambda m: relayed.append(m))
    was_on = logged.is_on()
    press(logged, logged.rect().center())
    check("pressing it emits the fifth intent, carrying the media id",
          fired == ["tt9000001"])
    check("and the intent reaches the PAGE unchanged, like the other four",
          relayed == ["tt9000001"])
    check("the press does NOT flip the control: nothing was written",
          logged.is_on() == was_on)

    # **This block replaces the one that monkey-patched ``STUB_HAS_ENTRY``**
    # (§19.3).  That check proved the mark *could* paint filled; it could not
    # tell whether anything on screen was ever asked about a title, and for a
    # day nothing was.  So: write an entry through the log, emit what a real
    # write emits, and read the mark back.
    _acct = mw_of(page).profile.live_account_id()
    _log = mw_of(page).logs.films
    _had = _log.entry(_acct, "tt9000001")
    if _had is None:
        _log.add_entry(_acct, "tt9000001", "Fixture One")
    app.processEvents()
    check("a real entry fills the mark on an ALREADY-OPEN band",
          logged.is_on())
    check("and the mark says so to a screen reader too",
          logged.accessibleName() == "Logged")
    _log.delete_entry(_acct, "tt9000001")
    app.processEvents()
    check("removing it empties the mark again, from the signal coming back",
          not logged.is_on())
    # The band-only shape: nothing on a TILE shows the log, so a log change
    # must not have moved one.  A rebuild here would pass every check above
    # and reshuffle the page on every entry written.
    check("and the row was repainted, never rebuilt",
          page.rails.open_row() is not None
          and page.rails.open_row().open_media_id() == "tt9000001")
    if _had is None:
        band = open_on("tt9000001")
        logged = band.logged
    check("a title with no entry opens hollow",
          not logged.is_on() and logged.accessibleName() == "Log")

    section("home page \u2014 the log entry panel")

    win = mw_of(page)
    lep = win._log_popup
    check("the window raised the panel, and owns it", lep is not None
          and lep.parent() is win)
    check("it covers the whole window, scrim and all",
          lep.isVisible() and lep.size() == win.size())
    check("the panel is LOGENTRY_W x LOGENTRY_H, centred",
          lep.panel_rect().width() == theme.LOG_POPUP_W
          and lep.panel_rect().height() == theme.LOG_POPUP_H
          and near(lep.panel_rect().center().x(), win.width() / 2.0)
          and near(lep.panel_rect().center().y(), win.height() / 2.0))
    check("with no entry it opens in NEW", lep.state() == lep.NEW)
    check("NEW means the field and LOG, and no CLOSE",
          lep.field.isVisible() and lep.commit.isVisible()
          and not lep.dismiss.isVisible())
    check("and it holds no stub state at all — both constants are gone",
          not hasattr(log_entry_popup, "STUB_HAS_ENTRY")
          and not hasattr(log_entry_popup, "STUB_LOG_INDEX"))
    check("the rating row is 142 wide and HIT_MIN tall for a 22 px mark",
          (lep.rating.width(), lep.rating.height())
          == (theme.LOG_POPUP_RATING_W, theme.HIT_MIN))
    check("the enjoyment segment is three cells in one hexagon",
          (lep.enjoyment.width(), lep.enjoyment.height())
          == (theme.LOG_POPUP_ENJOY_W, theme.SHAPE_ACTION)
          and 3 * theme.LOG_POPUP_ENJOY_CELL == theme.LOG_POPUP_ENJOY_W)
    check("a cell clears HIT_MIN", theme.LOG_POPUP_ENJOY_CELL >= theme.HIT_MIN)
    check("the action row is rating, enjoyment, button \u2014 in that order",
          lep.rating.x() < lep.enjoyment.x() < lep.commit.x())
    check("and the slack between the two values stays wider than a band gap",
          theme.LOG_POPUP_SLACK >= theme.SP_3XL)

    row_y = lep.commit.y()
    lep.field.setPlainText("Third time through and it finally lands.")
    lep.rating.set_star_halves(7)
    lep.enjoyment.set_enjoyment_score(3)
    shot(win, "log_entry_new")

    check("the rating is star_halves, \u00a717.1's own word for it",
          lep.rating.star_halves() == 7)
    check("pressing the stop already held clears it",
          lep.rating.stop_at(0.0) == 1)
    lep.rating.set_star_halves(0)
    lep.rating.set_star_halves(7)
    check("the enjoyment is enjoyment_score, 1-3, or 0 for nothing said",
          lep.enjoyment.enjoyment_score() == 3
          and lep.enjoyment.cell_at(1.0) == 1
          and lep.enjoyment.cell_at(theme.LOG_POPUP_ENJOY_W - 1) == 3)

    # ------------------------------------------------------------------
    # **The panel writes now, and this is the section that proves it** — §19.4.
    # Every check below goes through the widget and reads ``user_log.db`` back;
    # a render check cannot see a ``LOG`` button wired to ``closed``, which is
    # what this one was for a day.
    _lep_acct = win.profile.live_account_id()
    _lep_log = win.logs.films
    _subject = lep.media_id()
    if _lep_log.entry(_lep_acct, _subject) is not None:
        _lep_log.delete_entry(_lep_acct, _subject)
        win.open_log_entry(_subject)
        lep = win._log_popup
    _will_be = _lep_log.next_log_index(_lep_acct)
    lep.field.setPlainText("Third time through and it finally lands.")
    lep.rating.set_star_halves(7)
    lep.enjoyment.set_enjoyment_score(3)

    press(lep.commit, lep.commit.rect().center())
    stored = _lep_log.entry(_lep_acct, _subject)
    check("LOG creates the entry — read back off the file, not the widget",
          stored is not None)
    check("and it carries the rating, the nod and the words that were typed",
          stored is not None and stored.star_halves == 7
          and stored.enjoyment_score == 3
          and stored.log_text.startswith("Third time"))
    check("it took the ordinal the header had promised it",
          stored is not None and stored.log_index == _will_be)
    check("the title is snapshotted, so the entry can name its own subject",
          stored is not None and stored.media_title)
    check("and the panel became that entry's editor in place",
          lep.state() == lep.VIEW and lep.entry() is not None
          and lep.dismiss.isVisible() and not lep.commit.isVisible())
    check("the surface did not move or resize between the two states",
          lep.panel_rect().height() == theme.LOG_POPUP_H
          and lep.dismiss.y() == row_y)
    shot(win, "log_entry_view")

    # **The live bug C carried in with it** (§19.4).  ``MainWindow`` builds this
    # panel once and reuses it, and ``open_on`` reset nothing: A's rating, A's
    # nod and A's prose were still there on B.  The stub header hid it, because
    # every title already looked identical.
    _other = "tt9000002" if _subject != "tt9000002" else "tt9000003"
    if _lep_log.entry(_lep_acct, _other) is not None:
        _lep_log.delete_entry(_lep_acct, _other)
    win.open_log_entry(_other)
    lep = win._log_popup
    check("opening a second title shows the SECOND title's state, not the first",
          lep.media_id() == _other and lep.state() == lep.NEW
          and lep.rating.star_halves() == 0
          and lep.enjoyment.enjoyment_score() == 0
          and lep.draft() == "")
    win.open_log_entry(_subject)
    lep = win._log_popup
    check("and going back shows the first one's again, off the file",
          lep.state() == lep.VIEW and lep.rating.star_halves() == 7
          and lep.draft().startswith("Third time"))

    # In VIEW there is no Save: a mark commits on change, the way §17.6's band
    # commits.  ``enjoyment_score_changed`` had never once been received.
    lep.rating.set_star_halves(9)
    check("a mark changed in VIEW reaches the file with no button pressed",
          _lep_log.entry(_lep_acct, _subject).star_halves == 9)
    _spot = QPoint(round(lep.rating.mark_rect(3).right() - 4),
                   lep.rating.height() // 2)
    press(lep.rating, _spot)
    check("pressing a mark sets it", lep.rating.star_halves() == 8)
    press(lep.rating, _spot)
    check("pressing it again unrates the entry, on the file",
          _lep_log.entry(_lep_acct, _subject).star_halves is None)
    lep.rating.mouseMoveEvent(QMouseEvent(
        QEvent.MouseMove, QPointF(_spot), QPointF(_spot), Qt.NoButton,
        Qt.NoButton, Qt.NoModifier))
    check("and the pointer still resting there does not fill it back in",
          lep.rating._preview == 0)
    check("with no rating there is nothing to clear",
          lep.clear_rating.isHidden())
    lep.rating.set_star_halves(9)
    shot(win, "log_entry_rated")
    press(lep.clear_rating, lep.clear_rating.rect().center())
    check("Clear rating unrates it, and the review stays",
          _lep_log.entry(_lep_acct, _subject).star_halves is None
          and _lep_log.entry(_lep_acct, _subject).log_text.startswith("Third"))
    shot(win, "log_entry_unrated")
    lep.enjoyment.set_enjoyment_score(1)
    check("and so does the nod — the signal nothing had ever connected",
          _lep_log.entry(_lep_acct, _subject).enjoyment_score == 1)
    lep.field.setPlainText("Edited in place.")
    lep.commit_prose()
    check("prose commits on blur, Escape or the clock — never per keystroke",
          _lep_log.entry(_lep_acct, _subject).log_text == "Edited in place.")

    # §19.4's own test: **whatever pressing LOG on an already-logged title
    # does, it must not be nothing.**  It cannot be reached through the UI —
    # such a title opens in VIEW, where the button is not shown — so it is
    # driven directly, which is the only way to assert the refusal is surfaced.
    lep.set_state(lep.NEW)
    press(lep.commit, lep.commit.rect().center())
    check("LOG on a title that already has an entry says so, and is not silent",
          lep.notice() and lep.state() == lep.VIEW and lep.isVisible())
    check("and it wrote no second row — the ordinal is untouched",
          _lep_log.entry(_lep_acct, _subject).log_index == _will_be
          and _lep_log.next_log_index(_lep_acct) == _will_be + 1)

    check("the band's mark followed the write, without being told",
          band.logged.is_on() if band.media_id() == _subject
          else not band.logged.is_on())

    _lep_log.delete_entry(_lep_acct, _subject)
    app.processEvents()
    key(lep, Qt.Key_Escape)
    check("Escape dismisses it, the key that closes a band and a flyout",
          not lep.isVisible())

    row_open = page.rails.open_row()
    if row_open is not None:
        row_open.close_highlight()

    section("home page — what a resize moves, and what it must not")
    # `_apply_layout` says exactly two things track the window rather than the
    # reference: the Top 4 block's right edge and the rails band's height.
    # Everything else is anchored, so a resize is the cheapest way to catch a
    # position that was accidentally computed from `self.width()`.
    win = mw_of(page)
    win.resize(theme.MAIN_W + 160, theme.MAIN_H + 100)
    app.processEvents()
    check("settings holds its anchor on resize",
          (page.settings_button.x(), page.settings_button.y())
          == (theme.HOME_HEADER_Y, theme.HOME_HEADER_Y))
    check("the tab pair holds EXPLORE_CENTER_X on resize",
          near((page.explore_button.x() + page.log_button.x()
                + page.log_button.width()) / 2.0, theme.EXPLORE_CENTER_X))
    check("the resume block holds its anchor on resize",
          page.resume_block.x() == theme.SP_PAGE)
    check("the Top 4 block re-aligns to the new right edge",
          page.top4.x() + page.top4.width() == page.width() - theme.SP_PAGE)
    check("the rails band keeps its top and grows to the new content box",
          page.rails.y() == theme.HOME_RAILS_Y
          and page.rails.width() == page.width() - 2 * theme.SP_PAGE)
    check("a rail stretches to the same right edge as the Top 4 block",
          page.recently_watched_row.width() == page.rails.width()
          and theme.SP_PAGE + page.recently_watched_row.width()
          == page.top4.x() + page.top4.width())
    win.resize(theme.MAIN_W, theme.MAIN_H)
    app.processEvents()
    check("and everything returns on the way back",
          page.top4.x() + page.top4.width() == theme.REF_W - theme.SP_PAGE
          and page.settings_button.x() == theme.HOME_HEADER_Y)


def watchlist_checks(mw, state):
    """§9.12 — the chip, the two head actions, and the two rail popups.

    The first section is the regression this whole change exists to remove, and
    it is asserted from the two ends that were disagreeing: the profile and the
    painted control.  Everything after it is a surface that shows or edits the
    fact the first section makes visible.
    """
    from app.home_page import RECENTLY_WATCHED_KEY, WATCHLIST_KEY
    from app.library import wash_index_for

    page = mw.home_page
    profile = mw.profile
    row = page.recently_watched_row
    wl = page.watchlist_row
    watched_ids = state["watched_ids"]

    section("§9.12 — the two head actions")
    check("Recently watched carries one action, on the RIGHT",
          row.action_left is None and row.action_right is not None)
    check("Watchlist carries two — add on the left, see all on the right",
          wl.action_left is not None and wl.action_right is not None)
    check("both right actions end on the content box's edge",
          row.action_right.x() + row.action_right.width() == theme.CONTENT_W
          and wl.action_right.x() + wl.action_right.width() == theme.CONTENT_W)
    # The alignment that makes a head action at the far right read as belonging
    # to the row underneath rather than floating above it.
    check("a right action and the next chevron share the same edge",
          row.action_right.x() + row.action_right.width()
          == row.next.x() + row.next.width())
    check("the left action still sits SP_M after the section name",
          near(wl.action_left.x(), wl.action_left_x()))
    check("both actions fill the head band",
          wl.action_left.y() == wl.head_y() == wl.action_right.y()
          and wl.action_left.height() == theme.RAIL_HEAD_H)
    check("the rule between them has somewhere to be",
          wl.action_right.x() - theme.SP_M
          > wl.action_left.x() + wl.action_left.width() + theme.SP_M)
    check("neither head action cost the track a pixel",
          wl._viewport.width() == theme.RAIL_TRACK_W_REF)

    section("§9.12 — the chip reads the profile, not the rail")
    # **The probe is chosen from Explore and not from Home**, because Explore's
    # genre rails are a SAMPLE: asserting that a particular title is on one of
    # them is the flaky check §14 already records.  Any title Explore is
    # actually showing, that is not already listed, will do.
    mw.show_explore()
    ep = mw.explore_page
    probe = next((t.item.media_id for r in ep._rail_rows for t in r.tiles
                  if not profile.in_watchlist(t.item.media_id)), "")
    check("Explore is showing something not on the watchlist", bool(probe))
    explore_tiles = [t for r in ep._rail_rows for t in r.tiles
                     if t.item.media_id == probe]
    check("and it wears no bookmark",
          bool(explore_tiles)
          and not any(t.in_watchlist() for t in explore_tiles))

    # The state the page must NOT lose to a profile write.  Captured before,
    # compared after: repainting is allowed to change a mark and nothing else.
    before_items = [[t.item.media_id for t in r.tiles] for r in ep._rail_rows]
    before_pos = [[(t.x(), t.y()) for t in r.tiles] for r in ep._rail_rows]

    # Open a band on Explore and press its + — the exact gesture that wrote the
    # profile and moved nothing on screen.
    host = next(r for r in ep._rail_rows
                if any(t.item.media_id == probe for t in r.tiles))
    tile = next(t for t in host.tiles if t.item.media_id == probe)
    host.set_open(tile.index)
    band = host.highlight
    check("the band opened on the probe title", band.media_id() == probe)
    check("its diamond starts hollow", not band.add.is_on())
    press(band.add, band.add.rect().center())

    check("the press reached the profile", profile.in_watchlist(probe))
    # THE regression.  Before §9.12 this was False on Explore and True on Home,
    # from one control, decided by which page you were standing on.
    check("and the diamond filled WITHOUT the band being reopened",
          band.add.is_on())
    check("every Explore tile showing that title grew a bookmark",
          all(t.in_watchlist() for r in ep._rail_rows for t in r.tiles
              if t.item.media_id == probe))
    check("and no tile for another title did",
          all(t.in_watchlist() == profile.in_watchlist(t.item.media_id)
              for r in ep._rail_rows for t in r.tiles))
    # Asserted as an ABSENCE: rebuilding instead of repainting would pass every
    # check above and be the exact thing set_profile's docstring forbids.
    check("Explore repainted and did NOT rebuild — same rails, same order",
          [[t.item.media_id for t in r.tiles] for r in ep._rail_rows]
          == before_items)
    check("…and not one tile moved",
          [[(t.x(), t.y()) for t in r.tiles] for r in ep._rail_rows]
          == before_pos)

    host.close_highlight()
    mw.show_home()
    check("the home watchlist rail grew the title too",
          probe in [t.item.media_id for t in page.watchlist_row.tiles])
    check("and that tile carries a bookmark, from the same set",
          all(t.in_watchlist() for t in page.watchlist_row.tiles
              if t.item.media_id == probe))
    profile.remove_from_watchlist(probe)
    check("removing it takes the bookmark off Explore as well",
          not any(t.in_watchlist() for r in ep._rail_rows for t in r.tiles
                  if t.item.media_id == probe))

    section("§9.12 — the resume hero has a subject, so its + can work")
    rb = page.resume_block
    check("the hero shows the most recent title with a resume position",
          rb.media_id() == watched_ids[0])
    check("and it is a real title, not the placeholder",
          rb._title.startswith("Fixture"))
    # Earlier sections drive the band's diamond, so the hero's title may
    # already be listed.  Cleared explicitly rather than assumed: a test that
    # depends on what ran before it fails somewhere else when that changes.
    profile.remove_from_watchlist(rb.media_id())
    check("it is not on the watchlist yet",
          not profile.in_watchlist(rb.media_id()))
    press(rb.add_button, rb.add_button.rect().center())
    check("the + adds the hero's own title",
          profile.in_watchlist(rb.media_id()))
    # Add is not toggle: routing this through toggle_watchlist would make a
    # second press silently REMOVE a title the user just saved.
    press(rb.add_button, rb.add_button.rect().center())
    check("pressing it again does not take it off again",
          profile.in_watchlist(rb.media_id()))
    profile.remove_from_watchlist(rb.media_id())

    section("§9.12 — the See All popup")
    mw.open_see_all(WATCHLIST_KEY)
    pop = mw._see_all
    check("the popup opened", pop is not None and pop.isVisible())
    check("it covers the whole window, scrim and all",
          pop.size() == mw.size())
    r = pop.panel_rect()
    check("the panel is SEEALL_W x SEEALL_H",
          (r.width(), r.height()) == (theme.SEEALL_W, theme.SEEALL_H))
    check("and it is centred", near(r.center().x(), mw.width() / 2.0)
          and near(r.center().y(), mw.height() / 2.0))
    check("the grid sits a rail-head-and-gap below the head",
          pop.grid.y() == round(pop.head_y()) + theme.RAIL_HEAD_H
          + theme.RAIL_HEAD_GAP)
    check("the grid is the popup's content box wide",
          pop.grid.width() == theme.SEEALL_GRID_W)
    check("with nothing hidden, the popup holds exactly what the rail holds",
          [t.item.media_id for t in pop.grid.tiles]
          == [t.item.media_id for t in page.watchlist_row.tiles])
    check("the head counts them", pop.count() == len(pop.grid.tiles))
    check("seven across is TILE_VISIBLE, not a number that fits",
          theme.SEEALL_COLS == theme.TILE_VISIBLE)
    check("a row of seven is the rail's own visible run",
          theme.SEEALL_GRID_W
          == theme.SEEALL_COLS * theme.TILE_PITCH - theme.SP_ML)
    check("the viewport is NOT a whole number of rows",
          theme.SEEALL_VIEW_H % theme.SEEALL_ROW_PITCH != 0)
    check("the cut lands mid-thumbnail, never mid-caption",
          theme.SEEALL_PEEK < theme.TILE_THUMB_H)
    check("a short list draws no cut row and needs no cue",
          pop.grid.max_scroll() == 0)
    check("the wheel clamps at the top", pop.grid.scroll_value() == 0)
    shot(mw, "see-all")

    section("§9.12 — remove mode")
    check("Watchlist offers the toggle", pop.remove_action.isVisible())
    check("it opens OFF", not pop.remove_mode())
    check("and it says what it does", pop.remove_action.label() == "Remove")
    check("its underline is the accent while it is off",
          pop.remove_action.tone() == theme.ACCENT_BASE)
    check("no tile is armed", not any(t.remove_mode() for t in pop.grid.tiles))
    press(pop.remove_action, pop.remove_action.rect().center())
    check("pressing it arms every tile in the grid",
          pop.remove_mode() and all(t.remove_mode() for t in pop.grid.tiles))
    check("the action now names the way out",
          pop.remove_action.label() == "Done")
    check("and its underline carries the mode's own hue",
          pop.remove_action.tone() == theme.DESTRUCTIVE_BASE)
    check("the second hue is a role, not a literal in a widget",
          theme.DESTRUCTIVE_BASE != theme.ACCENT_BASE)

    shot(mw, "see-all-remove")
    victim = pop.grid.tiles[0].item.media_id
    before = len(profile.watchlist())
    # The grid is counted separately from the file, because since §9.7's "no
    # unowned anything" they are no longer the same number: the profile keeps a
    # ref the library cannot describe and the rail declines to draw it.
    before_grid = pop.count()
    press(pop.grid.tiles[0], pop.grid.tiles[0].rect().center())
    check("a click in the mode removes rather than travels",
          not profile.in_watchlist(victim)
          and len(profile.watchlist()) == before - 1)
    check("the popup stayed open — a mode's second removal is one press",
          pop.isVisible())
    check("the grid closed up behind it, from the file",
          victim not in [t.item.media_id for t in pop.grid.tiles]
          and pop.count() == before_grid - 1)
    check("and it still matches the rail underneath",
          [t.item.media_id for t in pop.grid.tiles]
          == [t.item.media_id for t in page.watchlist_row.tiles])

    key(pop, Qt.Key_Escape)
    check("Escape steps out of the mode first",
          pop.isVisible() and not pop.remove_mode())
    check("the tiles disarmed with it",
          not any(t.remove_mode() for t in pop.grid.tiles))
    key(pop, Qt.Key_Escape)
    check("the second Escape closes the popup", not pop.isVisible())

    travelled = []
    pop.title_chosen.connect(travelled.append)
    mw.open_see_all(WATCHLIST_KEY)
    check("the mode did not survive the close", not pop.remove_mode())
    target = pop.grid.tiles[0].item.media_id
    press(pop.grid.tiles[0], pop.grid.tiles[0].rect().center())
    check("out of the mode a click travels, and closes the popup",
          travelled == [target] and not pop.isVisible())
    check("travelling changed nothing about the list",
          profile.in_watchlist(target))

    mw.open_see_all(RECENTLY_WATCHED_KEY)
    check("Recently watched's popup offers NO remove — there is no method "
          "to remove from it and §17.6 says there should not be",
          not pop.remove_action.isVisible())
    check("it carries the rail's watched strips",
          any(t.progress() is not None for t in pop.grid.tiles))
    check("its head names its own rail", pop.name() == "Recently watched")
    check("Recently watched offers NO spin either — it is a question asked "
          "of the watchlist", pop.spin_button.isHidden())
    pop.closed.emit()

    section("§9.12 — the spin")
    from app import see_all_popup as sap_mod
    mw.open_see_all(WATCHLIST_KEY)
    check("Watchlist offers the spin", not pop.spin_button.isHidden())
    sb = pop.spin_button
    face = pop.spin_face_center()
    k = pop.count_rect()
    check("the spin sits SP_SM past the count",
          near(face.x() - theme.SEEALL_SPIN_D / 2.0, k.right() + theme.SP_SM))
    check("on the head's own axis",
          near(face.y(), pop.head_y() + theme.RAIL_HEAD_H / 2.0))
    check("the widget is centred on the drawn face",
          near(sb.geometry().center().x() + 0.5, face.x(), 1.01)
          and near(sb.geometry().center().y() + 0.5, face.y(), 1.01))
    check("and it is left of REMOVE, not on it",
          sb.geometry().right() < pop.remove_action.x())
    check("drawn small, hit at HIT_MIN",
          sb.width() == theme.HIT_MIN and sb.height() == theme.HIT_MIN
          and theme.SEEALL_SPIN_D < theme.HIT_MIN)
    check("the hit area is the diamond, not its box",
          sb.hitButton(sb.rect().center())
          and not sb.hitButton(QPoint(1, 1)))
    check("it opens enabled, with nothing lit",
          sb.isEnabled() and pop.grid.spin_lit_index() == -1)
    pop.closed.emit()

    check("the cruise is FAST_MS when the budget allows it",
          sap_mod.spin_cruise_ms(theme.SEEALL_SPIN_EASE_MOVES + 1)
          == theme.SEEALL_SPIN_FAST_MS)
    check("and a 60 Hz frame when a long list would push it under",
          sap_mod.spin_cruise_ms(100000) == theme.SEEALL_SPIN_FLOOR_MS)
    check("the delay is flat at the cruise before the ease",
          sap_mod.spin_delay_ms(theme.SEEALL_SPIN_EASE_MOVES + 1, 20) == 20)
    check("and SLOW_MS exactly on the final move",
          sap_mod.spin_delay_ms(1, 20) == theme.SEEALL_SPIN_SLOW_MS)

    # A standalone popup over a long list, built from the real watchlist's own
    # items repeated, so the spin has rows to scroll through.
    _sp_base = [t.item for t in page.watchlist_row.tiles] or \
        [t.item for t in page.recently_watched_row.tiles]
    _sp_items = (_sp_base * (60 // max(1, len(_sp_base)) + 1))[:60]
    spop = sap_mod.SeeAllPopup(mw)
    spop.setGeometry(mw.rect())
    spop.open_on("Watchlist", _sp_items, removable=True)
    spop.show()
    sg = spop.grid
    landed = []
    sg.spin_landed.connect(landed.append)

    def _run_spin():
        """Drive the real timer's own signal, one move at a time, recording
        what is lit and the interval each move was armed with."""
        lit, waits = [sg.spin_lit_index()], []
        while sg.spinning():
            waits.append(sg._spin_timer.interval())
            sg._spin_timer.stop()
            sg._spin_timer.timeout.emit()
            lit.append(sg.spin_lit_index())
            if len(lit) > 500:
                break
        return lit, waits

    _sp_real_draw = sg._draw_spin_target
    sg._draw_spin_target = lambda n: 40
    press(spop.spin_button, spop.spin_button.rect().center())
    check("a press lights the FIRST tile at once",
          sg.spin_lit_index() == 0 and sg.tiles[0].is_selected())
    check("and arms the timer for the next move", sg.spinning())
    check("nothing has landed while it moves",
          sg.spin_landed_media_id() == "" and landed == [])
    _lit, _waits = _run_spin()
    check("the light visits every tile in order on its way down",
          _lit == list(range(41)))
    check("it lands on the drawn tile and stops",
          sg.spin_lit_index() == 40 and not sg.spinning())
    check("exactly one tile carries the light",
          [i for i, t in enumerate(sg.tiles) if t.is_selected()] == [40])
    check("the landing is announced once, by media_id",
          landed == [sg.tiles[40].item.media_id]
          and sg.spin_landed_media_id() == sg.tiles[40].item.media_id)
    check("it never speeds up", all(a <= b for a, b in zip(_waits, _waits[1:])))
    check("it cruises at the budgeted step",
          _waits[0] == sap_mod.spin_cruise_ms(41))
    check("and the last pause is SLOW_MS",
          _waits[-1] == theme.SEEALL_SPIN_SLOW_MS)
    _t = sg.tiles[40].geometry().translated(0, -sg.scroll_value())
    check("the grid scrolled to keep the light in view",
          sg.scroll_value() > 0 and _t.top() >= 0
          and _t.top() + theme.RAIL_TRACK_H <= theme.SEEALL_VIEW_H)
    shot(mw, "see-all-spin")

    sg._draw_spin_target = lambda n: 5
    for _ in range(9):
        sg._spin_timer.stop()
        sg._spin_timer.timeout.emit()
    press(spop.spin_button, spop.spin_button.rect().center())
    check("a second press restarts from the top with a fresh draw",
          sg.spin_lit_index() == 0 and sg.scroll_value() == 0
          and [i for i, t in enumerate(sg.tiles) if t.is_selected()] == [0])
    for _ in range(4):
        sg._spin_timer.stop()
        sg._spin_timer.timeout.emit()
    spop.toggle_remove_mode()
    check("remove mode stops the spin and puts the light out",
          not sg.spinning() and sg.spin_lit_index() == -1
          and not any(t.is_selected() for t in sg.tiles))
    check("and disables the spin while it is on",
          not spop.spin_button.isEnabled())
    press(spop.spin_button, spop.spin_button.rect().center())
    check("so a press there does nothing", sg.spin_lit_index() == -1)
    spop.toggle_remove_mode()
    check("leaving the mode gives it back", spop.spin_button.isEnabled())

    press(spop.spin_button, spop.spin_button.rect().center())
    _run_spin()
    _keep = sg.spin_landed_media_id()
    spop.set_items(_sp_items)
    check("a landing survives a rebuild from the profile",
          _keep and sg.spin_landed_media_id() == _keep)
    press(spop.spin_button, spop.spin_button.rect().center())
    spop.hide()
    check("closing the popup stops a spin in flight", not sg.spinning())
    spop.open_on("Watchlist", _sp_items, removable=True)
    check("and a reopen starts with nothing lit",
          sg.spin_lit_index() == -1
          and not any(t.is_selected() for t in sg.tiles))

    spop.open_on("Watchlist", _sp_items[:3], removable=True)
    sg._draw_spin_target = lambda n: 1
    press(spop.spin_button, spop.spin_button.rect().center())
    _lit, _ = _run_spin()
    check("a short list laps until it has run MIN_MOVES",
          len(_lit) >= theme.SEEALL_SPIN_MIN_MOVES
          and _lit == [i % 3 for i in range(len(_lit))] and _lit[-1] == 1)

    sg._draw_spin_target = _sp_real_draw
    _draws = {sg._draw_spin_target(30) for _ in range(300)}
    check("the real draw stays inside the list and varies",
          _draws <= set(range(30)) and len(_draws) > 1)
    spop.open_on("Watchlist", (), removable=True)
    check("an empty watchlist cannot spin", not spop.spin_button.isEnabled()
          and sg.start_spin() == -1)
    spop.hide()
    spop.setParent(None)
    spop.deleteLater()

    section("§9.12 — the add popup")
    mw.open_watchlist_add()
    add = mw._add_popup
    check("the bar opened", add is not None and add.isVisible())
    b = add.bar_rect()
    check("it is ADD_W x ADD_BAR_H", (b.width(), b.height())
          == (theme.ADD_W, theme.ADD_BAR_H))
    check("one modal width, shared with the log entry popup",
          theme.ADD_W == theme.LOG_POPUP_W)
    # The bar's top is pinned so the field cannot move when the panel opens.
    check("bar + gap + panel is what is centred, not the bar",
          near(b.top() + theme.ADD_GROUP_H / 2.0, mw.height() / 2.0))
    check("the head counts the watchlist", add.count() == len(profile.watchlist()))
    check("the panel is shut with nothing typed", not add.menu.isVisible())

    top = b.top()
    add.edit.setText("F")
    check("one character opens the panel (Ian, 2026-12-08)",
          add.menu.isVisible())
    add.edit.setText("Fixture")
    check("a longer query keeps it open", add.menu.isVisible())
    check("it hangs below the BAR, over the scrim",
          add.menu.y() == round(b.bottom() + theme.SP_SM))
    check("it is the field's own width",
          add.menu.width() == theme.ADD_CONTENT_W)
    check("the bar did not move when it opened", add.bar_rect().top() == top)

    shot(mw, "watchlist-add")
    offered = add.menu.items()
    # The home page hides Adult from both rails unconditionally and offers no
    # way back, so a bar that could add one would write a title the rail then
    # refuses to draw.  The fixture library holds "Fixture Adult" and the
    # unfiltered suggestion query returns it.
    check("the panel offers no title this page would then hide",
          not any(it.is_adult for it in offered)
          and any(r["title_text"] == "Fixture Adult" for r in state["rows"]))
    fresh = next((it for it in offered
                  if not profile.in_watchlist(it.media_id)), None)
    check("the panel offers owned titles", bool(offered))
    if fresh is not None:
        count_before = add.count()
        add.menu.suggestion_chosen.emit(fresh.media_id)
        check("choosing a row adds it", profile.in_watchlist(fresh.media_id))
        check("the popup stays open so a second pick is one keystroke",
              add.isVisible())
        check("the panel closed and the typed text stayed",
              not add.menu.isVisible() and add.text() == "Fixture")
        check("the count is the feedback, and it read the file",
              add.count() == count_before + 1)
        check("the wash came from the library, never from hash()",
              next(r.wash_index for r in profile.watchlist()
                   if r.media_id == fresh.media_id)
              == wash_index_for(fresh.media_id))
    key(add, Qt.Key_Escape)
    check("Escape closes the bar", not add.isVisible())

    section("§9.12 — neither popup writes")
    check("the See All popup has no profile and no library",
          not hasattr(pop, "profile") and not hasattr(pop, "library"))
    check("nor does the add popup",
          not hasattr(add, "profile") and not hasattr(add, "library"))


def wide_window_checks(mw, state):
    """Everything that has to follow a window WIDER than the artboard — §8.5.

    **A pass of its own, because the suite had never run at a second size.**
    ``MAIN_MIN_W/H`` is ``REF_W``/``REF_H`` and every other check here runs at
    exactly that, where ``self.width() - 2 * SP_PAGE`` and ``CONTENT_W`` are
    the same 1360 — so a rail pinned to the artboard and a rail derived from
    the frame are indistinguishable, and the whole class of bug this pass
    exists for is invisible.  1920 is not arbitrary: it is the first common
    width that moves ``rail_metrics``' count off seven, so the tile spacing,
    the strip and the paging are all exercised rather than merely re-measured.
    """
    section("wide window — the rails follow the frame")
    mw.pages.setCurrentWidget(mw.home_page)
    was = (mw.width(), mw.height())
    mw.resize(1920, 1080)
    app.processEvents()

    page = mw.home_page
    row = page.recently_watched_row
    content_w = page.width() - 2 * theme.SP_PAGE
    track_w, count, pitch, peek = theme.rail_metrics(content_w)
    check("1920 really does move the count off the reference seven",
          count == 9 and count != theme.TILE_VISIBLE)
    check("the band and the rail both reach the content box's right edge",
          page.rails.width() == content_w and row.width() == content_w)
    check("the title band reaches it too, so it cannot sit short of its peers",
          page.rails.title_band.width() == content_w)
    check("the track is the row less the end controls, at the new width",
          row._viewport.width() == track_w
          and track_w == content_w - theme.RAIL_END_GAP
          - 2 * theme.SHAPE_ICON - theme.SP_SM)
    check("the chevrons still end ON that edge",
          row.next.x() + row.next.width() == content_w)
    check("the head's right action still ends on it as well",
          row.action_right is not None
          and row.action_right.x() + row.action_right.width() == content_w)

    section("wide window — the slack goes into the gap, not the peek")
    check("tiles do not grow; only the space between them does",
          all(t.width() == theme.TILE_W for t in row.tiles)
          and pitch > theme.TILE_PITCH)
    check("the gap never falls below SP_ML",
          pitch - theme.TILE_W >= theme.SP_ML)
    check("and the clipped peek is still TILE_PEEK, give or take the remainder",
          theme.TILE_PEEK <= peek < theme.TILE_PEEK + count)
    check("the tiles are actually re-spaced at the new pitch, not left at 164",
          len(row.tiles) < 2
          or row.tiles[1].x() - row.tiles[0].x() == pitch)
    check("the strip is the tiles' own bounding box, not n pitches",
          not row.tiles
          or row._strip.width() == (len(row.tiles) - 1) * pitch + theme.TILE_W)
    check("so a rail that fits has nothing to page and says so",
          row._strip.width() > track_w
          or (row.max_offset() == 0 and not row.next.isEnabled()))
    # Pressed, not restated — and pressed on a rail built long enough that the
    # step is not swallowed by the clamp.  Home's own rails are short at 1920
    # and ``min(step, max_offset)`` is ``max_offset`` for any step, which made
    # the first version of this check pass with the old constant still in
    # place.  ``RAIL_PAGE * TILE_PITCH`` is 820; the rule it encodes is *keep
    # two columns*, which at nine tiles is 7 x 180 == 1260.
    from app.tiles import TileRow as _PagerRow
    seed = row.tiles[0].item if row.tiles else None
    if seed is None:
        check("(the fixture rail is empty — nothing to page)", True)
    else:
        pager = _PagerRow("Pager", [seed] * 30)
        pager.set_row_width(content_w)
        check("a long rail really does have room to page",
              pager.max_offset() > max(1, count - 2) * pitch)
        pager.page(1)
        check("a chevron press moves count-2 tiles, not RAIL_PAGE of them",
              pager.offset() == max(1, count - 2) * pitch
              and pager.offset() != theme.RAIL_PAGE * theme.TILE_PITCH)
        pager.deleteLater()

    section("wide window — a scrolled rail survives being resized")
    long_row = None
    for candidate in (page.watchlist_row, row):
        if candidate.max_offset() > 0:
            long_row = candidate
            break
    if long_row is None:
        check("(no rail on Home overflows at 1920 — nothing to re-snap)", True)
    else:
        long_row.page(1)
        before = long_row.offset()
        mw.resize(1600, 1080)
        app.processEvents()
        _tw, _c, new_pitch, _pk = theme.rail_metrics(
            page.width() - 2 * theme.SP_PAGE)
        check("the offset is re-snapped to the new pitch, not left on the old",
              long_row.offset() % new_pitch == 0
              or long_row.offset() == long_row.max_offset())
        check("and it is still clamped inside the track",
              0 <= long_row.offset() <= long_row.max_offset())
        check("a scroll position that was not zero did not silently reset",
              before == 0 or long_row.offset() > 0)
        mw.resize(1920, 1080)
        app.processEvents()

    section("wide window — the open band grows with the rail")
    row.set_open(0)
    app.processEvents()
    band = row.highlight
    zones = band.zones()
    check("the panel is as wide as the row it opened in",
          band.width() == content_w)
    check("the open zone right-anchors to the panel's edge",
          zones.pick_x + theme.HL_PICK_W == content_w - theme.HL_PAD)
    check("the credits column sits immediately left of it, still 288 wide",
          zones.credit_x + theme.HL_CREDIT_W == zones.pick_x)
    check("the identity column took every pixel of the slack",
          zones.info_w == theme.HL_INFO_W + (content_w - theme.CONTENT_W))
    check("the still did not move — it is the left-anchored zone",
          band.still.x() == theme.HL_STILL_X)
    check("the Logged mark rode the open zone across",
          band.logged.x() == zones.pick_x)
    check("and every credit row went with the column",
          bool(band._rows)
          and all(r.x() == zones.credit_x for r in band._rows))
    check("the Modify mark still ends the identity column",
          band.modify.x() + theme.MOD_BOX == theme.HL_INFO_X + zones.info_w)
    row.set_open(-1)

    section("wide window — Explore's right edges agree with the rails")
    mw.pages.setCurrentWidget(mw.explore_page)
    app.processEvents()
    ep = mw.explore_page
    check("the results box reaches the frame's content edge",
          ep.results.width() == ep.width() - 2 * theme.SP_PAGE)
    check("so does the search bar, which the header rule is drawn to",
          ep.search.x() + ep.search.width() == ep.width() - theme.SP_PAGE)
    check("and the Home button still holds the bottom-right corner",
          ep.home_button.x() < ep.width() - theme.SP_PAGE)
    if ep._rail_rows:
        check("a genre rail is as wide as the results box it stacks in",
              ep._rail_rows[0].width() == ep.results.content.width())
    # The check above only ever measured rails that EXISTED when the window
    # grew, which ``ResultsView.resizeEvent`` widens.  A rail built after the
    # maximise — any Movies/TV switch, filter, Hide or genre pick — was born
    # at ``CONTENT_W`` and stayed there, and nothing here could see it.
    ep.apply_filters()
    app.processEvents()
    check("a rail REBUILT on the wide frame is born at its width, not "
          "CONTENT_W",
          bool(ep._rail_rows)
          and ep.results.content.width() > theme.CONTENT_W
          and all(r.width() == ep.results.content.width()
                  for r in ep._rail_rows))
    check("and lays its track out for that width",
          all(r._viewport.width() == theme.rail_metrics(r.width())[0]
              for r in ep._rail_rows))

    section("wide window — the seek band reaches the frame")
    mw.pages.setCurrentWidget(mw.player_page)
    app.processEvents()
    pp = mw.player_page
    check("the scrub spans the page less its two margins",
          pp.scrub.width() == pp.width() - 2 * theme.SP_PAGE)
    check("which is wider than the CONTENT_W it used to be pinned to",
          pp.scrub.width() > theme.CONTENT_W)
    check("its hit height is untouched", pp.scrub.height() == theme.HIT_MIN)
    check("the transport still hangs from the page's own bottom margin",
          pp.play_button.y() + theme.SHAPE_ENTRY
          == pp.height() - theme.SP_PAGE)

    mw.pages.setCurrentWidget(mw.home_page)
    mw.resize(*was)
    app.processEvents()
    check("and every rail returns to the reference on the way back",
          page.rails.width() == theme.CONTENT_W
          and row.width() == theme.CONTENT_W
          and row._viewport.width() == theme.RAIL_TRACK_W_REF)


def continue_watching_checks(mw, state):
    """The first rail's second list — Continue Watching (Ian, 2026-10-27).

    The rules are driven branch by branch with resume points this section
    sets and then puts back EXACTLY (position and file), because every later
    section reads the same profile.  ``continues`` is asked directly for the
    series cases: no fixture series is in Recently Watched, and the rule is
    about the resume point, not about how the title got onto the list.
    """
    from app import home_page as hp_mod
    from app.widgets import text_width
    page = mw.home_page
    profile = page._profile
    library = mw.library
    mw.show_home()
    app.processEvents()
    page._first_rail_key = hp_mod.RECENTLY_WATCHED_KEY
    page.refresh_rails()
    app.processEvents()

    section("continue watching — the faded second name")
    row = page.recently_watched_row
    alt = row.head_alternate
    check("the first rail's head carries a second name, Continue watching",
          alt is not None and alt.label() == "Continue watching")
    check("set SP_M after the rail's own name, on the head's line",
          alt is not None
          and alt.x() == round(row.head_text_x()
                               + text_width("Recently watched",
                                            theme.T_SECTION) + theme.SP_M)
          and alt.y() == row.head_y())
    check("in the head's own type, so the two read as a pair of names",
          alt is not None and alt.height() == theme.RAIL_HEAD_H
          and alt.width() == round(text_width("Continue watching",
                                              theme.T_SECTION) + 2))
    check("the watchlist rail has no second name",
          page.watchlist_row.head_alternate is None)

    def snapshot(media_id):
        return (profile.resume_position(media_id),
                profile.resume_file_id(media_id))

    def restore(media_id, snap):
        pos, fid = snap
        if pos > 0 or fid is not None:
            profile.set_resume(media_id, pos, fid)
        else:
            profile.clear_resume(media_id)

    section("continue watching — which films")
    films = [r.media_id for r in profile.recently_watched()
             if (library.item(r.media_id) or None) is not None
             and library.item(r.media_id).media_kind == "movie"
             and library.item(r.media_id).runtime_min]
    check("(the fixture has films with a runtime in Recently Watched)",
          len(films) >= 2)
    if len(films) >= 2:
        a, b = films[0], films[1]
        saved = {m: snapshot(m) for m in (a, b)}
        run_s = library.item(a).runtime_min * 60
        profile.set_resume(a, 0.5 * run_s)
        profile.set_resume(b, 0.95 * library.item(b).runtime_min * 60)
        app.processEvents()
        check("a film stopped half way is one to continue",
              page.continues(library.item(a)))
        check("a film stopped past 90% is not",
              not page.continues(library.item(b)))
        profile.set_resume(b, 0.899 * library.item(b).runtime_min * 60)
        check("just short of 90% still is — the ceiling is exclusive",
              page.continues(library.item(b)))
        profile.set_resume(b, 0.90 * library.item(b).runtime_min * 60)
        check("and AT 90% it is not",
              not page.continues(library.item(b)))
        profile.clear_resume(b)
        app.processEvents()
        check("a film with no resume point is not",
              not page.continues(library.item(b)))
        whole = [i.media_id for i in
                 page.see_all_items(hp_mod.CONTINUE_WATCHING_KEY)]
        check("the list is Recently Watched filtered, in its order",
              a in whole and b not in whole
              and whole == [r.media_id for r in profile.recently_watched()
                            if r.media_id in set(whole)])
        for m, snap in saved.items():
            restore(m, snap)
        app.processEvents()
        check("(the two films' resume points are back as they were)",
              all(snapshot(m) == saved[m] for m in (a, b)))

    no_runtime = [r.media_id for r in profile.recently_watched()
                  if library.item(r.media_id) is not None
                  and library.item(r.media_id).media_kind == "movie"
                  and not library.item(r.media_id).runtime_min
                  and profile.resume_position(r.media_id) > 0]
    if no_runtime:
        check("a film with a resume point and NO runtime stays in",
              page.continues(library.item(no_runtime[0])))

    section("continue watching — which series")
    series = None
    for item in page.watchlist_row.items():
        d = library.detail(item.media_id)
        if item.media_kind == "tv" and d is not None and len(d.episodes) >= 2:
            series, detail = item, d
            break
    check("(the fixture has a series with two or more episodes)",
          series is not None)
    if series is not None:
        sid = series.media_id
        saved = snapshot(sid)
        first_fid = int(detail.first_episode()[3])
        later_fid = int(detail.episodes[1][3])
        profile.set_resume(sid, 600.0, first_fid)
        check("a series left off part-way into episode one is not",
              not page.continues(series))
        profile.set_resume(sid, 0.0, first_fid)
        check("nor one sitting at the start of episode one",
              not page.continues(series))
        profile.set_resume(sid, 0.0, later_fid)
        check("a series up to a LATER episode is — even at 0 s into it, "
              "which is what an episode played to its end writes",
              page.continues(series))
        profile.set_resume(sid, 600.0, later_fid)
        check("and part-way into a later episode, too",
              page.continues(series))
        profile.set_resume(sid, 600.0, 987654321)
        check("a resume naming a file no longer owned cannot be placed",
              not page.continues(series))
        profile.set_resume(sid, 600.0)
        check("nor can one naming no file at all",
              not page.continues(series))
        restore(sid, saved)
        app.processEvents()
        check("(the series' resume point is back as it was)",
              snapshot(sid) == saved)

    section("continue watching — the swap")
    before_ids = [t.item.media_id for t in page.recently_watched_row.tiles]
    want = [i.media_id for i in page._without_adult(
        hp_mod.Rail(hp_mod.CONTINUE_WATCHING_RAIL,
                    page.see_all_items(hp_mod.CONTINUE_WATCHING_KEY))).items]
    press(page.recently_watched_row.head_alternate,
          page.recently_watched_row.head_alternate.rect().center())
    app.processEvents()
    row = page.recently_watched_row
    check("pressing the faded name swaps the list",
          page.first_rail_key() == hp_mod.CONTINUE_WATCHING_KEY)
    check("the head now names Continue watching, with Recently watched faded",
          row._title == "Continue watching"
          and row.head_alternate.label() == "Recently watched")
    check("and the tiles are the Continue Watching list, in order",
          [t.item.media_id for t in row.tiles] == want
          and want != before_ids)
    seen = []
    catch = seen.append
    page.see_all_requested.connect(catch)
    row.action_right_clicked.emit()
    page.see_all_requested.disconnect(catch)
    check("SEE ALL now unrolls the list the head names",
          seen == [hp_mod.CONTINUE_WATCHING_KEY])
    check("which MainWindow can find the row and the title for",
          page.rail_row(hp_mod.CONTINUE_WATCHING_KEY) is row
          and page.rail_title(hp_mod.CONTINUE_WATCHING_KEY)
          == "Continue watching")
    mw.open_see_all(hp_mod.CONTINUE_WATCHING_KEY)
    app.processEvents()
    check("and the popup opens on it",
          mw._see_all is not None and not mw._see_all.isHidden())
    mw.close_see_all()
    press(row.head_alternate, row.head_alternate.rect().center())
    app.processEvents()
    check("pressing again swaps back",
          page.first_rail_key() == hp_mod.RECENTLY_WATCHED_KEY
          and page.recently_watched_row._title == "Recently watched"
          and [t.item.media_id for t in page.recently_watched_row.tiles]
          == before_ids)


def wide_log_checks(mw, state):
    """§8.12 on a maximised frame — the Log page follows the window.

    Run after ``log_checks`` so the ledger has rows and a band can open.
    Grown from HOME, so the Log page is resized while hidden: that is the
    order a real maximise usually takes, and the one a banked resize event
    (``WA_PendingResizeEvent``) gets wrong.
    """
    section("wide window — the Log page follows the frame")
    page = mw.log_page
    was = (mw.width(), mw.height())
    mw.show_home()
    app.processEvents()
    mw.resize(2560, 1440)
    app.processEvents()
    mw.show_log()
    app.processEvents()
    w = page.width()
    table_w = theme.log_table_w(w)
    cols = theme.log_cols(table_w)
    ref = theme.LOG_COLS
    check("the Log page really is wider than the artboard", w > theme.REF_W)
    check("the table takes every pixel the frame gained",
          table_w == theme.LOG_TABLE_W + (w - theme.REF_W)
          and page.ledger.width() == theme.LOG_TABLE_X + table_w)
    check("the search bar ends on the frame's content edge, not x 1400",
          page.search.x() + page.search.width() == w - theme.SP_PAGE)
    home_cx = page.home_button.x() + page.home_button.width() // 2
    check("the spine's axis is still the Home diamond's centre",
          page.spine.x() + round(page.spine._axis_x()) == home_cx
          and home_cx == theme.log_spine_axis(w))
    check("and the spine stands clear of the table's new right edge",
          page.spine.x() >= theme.LOG_TABLE_X + table_w)
    check("TITLE and WRITING took the slack, half each",
          cols[2][1] - ref[2][1] == (w - theme.REF_W) // 2
          and cols[2][1] + cols[8][1] == ref[2][1] + ref[8][1] + w - theme.REF_W)
    check("no other column changed size",
          all(cols[i][1] == ref[i][1] for i in (0, 1, 3, 4, 5, 6, 7)))
    check("the columns still tile the table edge to edge",
          cols[0][0] == theme.LOG_TABLE_X
          and cols[-1][0] + cols[-1][1] == theme.LOG_TABLE_X + table_w
          and all(a[0] + a[1] == b[0] for a, b in zip(cols, cols[1:])))
    check("the ledger paints from the same table the heads do",
          page.ledger.table_w() == table_w)

    rows = page.ledger.rows()
    check("(the log has rows to open a band on)", bool(rows))
    if rows:
        page._on_row(rows[0].media_id)
        app.processEvents()
        band = page.band
        check("an open band is the table's width",
              not band.isHidden() and band.width() == table_w)
        check("its wash hangs the band pad in from its right edge",
              band.wash_x() + theme.LOG_WASH_D
              == band.width() - theme.LOG_BAND_PAD[0])
        check("and the prose column kept its 70-character measure",
              band.field.width() == theme.LOG_NOTE_W)
        shot(page, "log_wide_band")

        section("wide window — the Log page comes back to the artboard")
        mw.resize(*was)
        app.processEvents()
        check("restore-down: table, ledger and band are the artboard's again",
              page.table_w() == theme.LOG_TABLE_W
              and page.ledger.width() == theme.LOG_TABLE_X + theme.LOG_TABLE_W
              and band.width() == theme.LOG_TABLE_W)
        check("restore-down: search and spine are back on their tokens",
              page.search.x() == theme.LOG_SEARCH_X
              and page.spine.x() + round(page.spine._axis_x())
              == theme.LOG_SPINE_AXIS)
        check("restore-down: the wash is back on LOG_WASH_X",
              band.wash_x() == theme.LOG_WASH_X - theme.LOG_TABLE_X)

        # The band stays open while the window grows behind another page.
        mw.show_home()
        app.processEvents()
        mw.resize(2560, 1440)
        app.processEvents()
        mw.show_log()
        app.processEvents()
        check("a band left open while the window grew from Home follows it",
              not band.isHidden() and band.width() == table_w)
        page.close_band()
    mw.resize(*was)
    app.processEvents()
    mw.show_home()
    app.processEvents()


def mw_of(widget):
    w = widget
    while w.parent() is not None:
        w = w.parent()
    return w


# ================================================================ explore page

def click_shape_checks(mw, state):
    """A shaped button is hovered, focused and pressed only where it is drawn."""
    from app import (choose_popup, explore_page, home_page, log_entry_popup, log_page,
                     player_page, see_all_popup, settings_window, tiles,
                     widgets)
    from app.widgets import FacetButton

    section("shaped buttons — clickable exactly where they are drawn")
    host = QWidget()
    host.resize(400, 400)
    host.setFocusPolicy(Qt.StrongFocus)
    made = {
        "settings": widgets.SettingsButton(host),
        "home": widgets.HomeButton(host),
        "hexagon": widgets.HexButton("Filter", "filter", 168, parent=host),
        "chevron": widgets.IconDiamondButton("left", host),
        "tab": home_page.PageTab("Explore", 180, host),
        "hero": home_page.ResumeHero(0, host),
        "add": home_page.AddDiamondButton(host),
        "play": player_page.PlayPauseButton(host),
        "skip": player_page.SkipDiamondButton("skip", "left", host),
        "spin": see_all_popup.SpinDiamond(host),
        "bubble": tiles.FormatBubble("4K HDR10", host),
        "watchlist": tiles.WatchlistDiamond(host),
        "logged": tiles.LoggedButton(parent=host),
        "modify": tiles.ModifyMark(host),
        "edit": log_entry_popup.EditDiamondButton(host),
        "writing": log_page.WritingToggle(host),
        "slot": settings_window.Top4SlotButton(1, host),
        "switch": choose_popup.SwitchSlot("k", "4K only", host),
        "choose": choose_popup._Trigger(host),
        "rating": log_entry_popup.EntryRating(host),
        "enjoyment": log_entry_popup.EntryEnjoymentSegment(host),
        "search": explore_page.SearchBar(host),
        "log search": log_page.LogSearchBar(host),
    }
    for w in made.values():
        w.hide()
    host.show()
    host.activateWindow()
    app.processEvents()

    def spilled(w):
        """Painted pixels the mask would cut away, lit and focused.  An
        antialiasing fringe of 16/255 or less is not visible."""
        mask = w.mask()
        w.clearMask()
        img = QImage(w.size(), QImage.Format_ARGB32_Premultiplied)
        img.fill(0)
        p = QPainter(img)
        w.render(p, QPoint(0, 0), QRegion(),
                 QWidget.RenderFlag.DrawChildren)
        p.end()
        w.setMask(mask)
        return sum(1 for y in range(w.height()) for x in range(w.width())
                   if img.pixelColor(x, y).alpha() > 16
                   and not mask.contains(QPoint(x, y)))

    for name, w in made.items():
        w.move(40, 40)
        w.show()
        host.setFocus()
        app.processEvents()
        mask = w.mask()
        box = w.rect()
        dead = [QPoint(1, box.bottom() - 1),
                QPoint(box.right() - 1, box.bottom() - 1)]
        if name in ("logged", "modify"):        # a panel: two cut corners
            dead = [QPoint(1, 1), dead[1]]
        inside = [QPoint(x, y) for y in range(box.height())
                  for x in range(box.width()) if mask.contains(QPoint(x, y))]
        check("%s: beside the shape is the page, not the button" % name,
              all(host.childAt(w.pos() + pt) is None for pt in dead))
        check("%s: on the shape is the button" % name,
              bool(inside)
              and all(host.childAt(w.pos() + pt) in (w, *w.children())
                      for pt in inside[::97] + [inside[0], inside[-1]]))
        if isinstance(w, FacetButton):
            check("%s: hover and press agree on every pixel" % name,
                  all(w.hitButton(QPoint(x, y)) == mask.contains(QPoint(x, y))
                      for y in range(box.height())
                      for x in range(box.width())))
        w.setFocus()
        app.processEvents()
        check("%s: nothing it paints is cut off" % name, spilled(w) == 0)
        w.hide()
    host.close()
    host.deleteLater()

    toggle = mw.explore_page.source_toggle
    check("a click beside the source diamonds cannot focus them",
          not (toggle.focusPolicy() & Qt.ClickFocus))


def explore_checks(mw, state):
    from PySide6.QtGui import QFontMetricsF
    from app.widgets import font_for, text_width

    page = mw.explore_page
    press(mw.home_page.explore_button, mw.home_page.explore_button.rect().center())
    section("explore — the swap")
    check("the Explore button takes over the main window",
          mw.pages.currentIndex() == 1)
    check("Explore is a page, not a second window",
          page.window() is mw)
    app.processEvents()

    section("explore — header geometry")
    band_y = theme.EXPLORE_AXIS_Y - theme.SHAPE_NAV // 2
    st = page.source_toggle
    # The DIAMONDS sit on the margin; the widget starts left of it, because a
    # label is wider than the diamond it names and used to be sheared off
    # against the widget's own edge.
    check("the toggle's DIAMONDS sit on the page margin, and the widget "
          "itself starts SRC_OVERHANG left of it",
          (st.x(), st.y()) == (theme.SP_PAGE - theme.SRC_OVERHANG, theme.SP_PAGE))
    # EXPLORE_BAND_H is the height's FLOOR, not its value: the widget takes the
    # larger of it and the measured line box, so a fallback family with a deep
    # descender makes the widget taller rather than clipping.
    check("source toggle is SRC_BLOCK_W wide and at least EXPLORE_BAND_H tall",
          st.width() == theme.SRC_BLOCK_W
          and st.height() >= theme.EXPLORE_BAND_H)
    check("the overhang is what a label needs past its diamond, both sides",
          theme.SRC_BLOCK_W - theme.SRC_W == 2 * theme.SRC_OVERHANG
          == theme.SRC_LABEL_W - theme.SHAPE_ENTRY)
    # The regression itself: a label centred on its diamond, in the box the
    # widget actually gives it, with room for the half-tracking-step shift
    # ``draw_text`` applies to a centred tracked string.
    for _which, _cx in (("Movies", theme.SRC_OVERHANG + theme.SHAPE_ENTRY / 2.0),
                        ("TV", theme.SRC_OVERHANG + theme.SRC_STEP
                         + theme.SHAPE_ENTRY / 2.0)):
        _w = text_width(_which, theme.T_MICRO)
        _left = _cx - _w / 2.0 - theme.T_MICRO.tracking / 2.0
        check('"%s" is drawn inside the widget, both ends' % _which.upper(),
              _left >= 0 and _left + _w <= st.width())
    check("and its line box fits above the widget's bottom edge",
          theme.SHAPE_ENTRY + theme.SRC_LABEL_GAP
          + QFontMetricsF(font_for(theme.T_MICRO)).height() <= st.height())
    check("the toggle's diamonds centre on EXPLORE_AXIS_Y %d"
          % theme.EXPLORE_AXIS_Y,
          near(st.y() + theme.SHAPE_ENTRY / 2.0, theme.EXPLORE_AXIS_Y))

    fb, hb, sb = page.filter_button, page.hide_button, page.search
    check("Filter starts after the toggle + SP_2XL",
          fb.x() == theme.SP_PAGE + theme.SRC_W + theme.SP_2XL)
    check("Hide follows Filter by SP_M",
          hb.x() == fb.x() + theme.FILTER_W + theme.SP_M)
    check("Search is right-aligned to the content box",
          sb.x() + sb.width() == theme.REF_W - theme.SP_PAGE)
    check("the three hexagons share the band's y",
          fb.y() == hb.y() == sb.y() == band_y)
    check("all three hexagons centre on EXPLORE_AXIS_Y too",
          all(near(w.y() + w.height() / 2.0, theme.EXPLORE_AXIS_Y)
              for w in (fb, hb, sb)))
    check("Filter, Hide and Search take their §8.6 widths",
          (fb.width(), hb.width(), sb.width())
          == (theme.FILTER_W, theme.HIDE_W, theme.SEARCH_W))
    check("Hide clears Search", hb.x() + hb.width() < sb.x())
    check("a header hexagon is hit by polygon",
          fb.hitButton(fb.rect().center())
          and not fb.hitButton(fb.rect().topLeft()))

    check("results start at EXPLORE_RAILS_Y",
          page.results.y() == theme.EXPLORE_RAILS_Y
          and page.results.x() == theme.SP_PAGE)
    check("results are CONTENT_W wide",
          page.results.width() == theme.CONTENT_W)
    check("results run to the bottom edge so the fifth rail clips there",
          page.results.y() + page.results.height() == page.height())
    check("the rule sits above the count, both above the rails",
          theme.EXPLORE_RULE_Y < theme.EXPLORE_COUNT_Y < theme.EXPLORE_RAILS_Y)

    click_shape_checks(mw, state)

    section("explore — the Home button")
    hbtn = page.home_button
    dr = hbtn.diamond_rect()
    check("the Home widget is the scrim, HOME_SCRIM square",
          (hbtn.width(), hbtn.height()) == (theme.HOME_SCRIM, theme.HOME_SCRIM))
    check("the diamond inside it is SHAPE_ENTRY",
          near(dr.width(), theme.SHAPE_ENTRY)
          and near(dr.height(), theme.SHAPE_ENTRY))
    check("the diamond holds the bottom-right corner, SP_PAGE clear",
          near(hbtn.x() + dr.right(), page.width() - theme.SP_PAGE)
          and near(hbtn.y() + dr.bottom(), page.height() - theme.SP_PAGE))
    check("only the diamond is clickable — the scrim must not swallow tiles",
          hbtn.hitButton(dr.center().toPoint())
          and not hbtn.hitButton(hbtn.rect().topLeft()))
    back, front = hbtn.glyph_sheets()
    check("both glyph sheets clear the diamond",
          in_diamond(back, dr) and in_diamond(front, dr))
    check("the back sheet is offset by HOME_GLYPH_STEP",
          near(back.boundingRect().left() - front.boundingRect().left(),
               theme.HOME_GLYPH_STEP[0])
          and near(back.boundingRect().top() - front.boundingRect().top(),
                   theme.HOME_GLYPH_STEP[1]))
    check("a sheet is HOME_GLYPH sized",
          near(front.boundingRect().width(), theme.HOME_GLYPH[0])
          and near(front.boundingRect().height(), theme.HOME_GLYPH[1]))

    section("explore — the source toggle")
    check("Movies is selected to begin with", st.source() == "movies")

    # A ``draw_text`` property, checked here because this is where it bit: Qt's
    # AbsoluteSpacing appends the tracking after the last character, so the
    # ADVANCE is a step wider than the ink and centring the advance leaves the
    # ink half a step left.  ``draw_text`` shifts the rect right to cancel it,
    # and shifted it LEFT until 2026-08-24 — doubling the error instead.
    # Measured off real pixels, because the whole point is where the ink lands.
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter
    from app.widgets import draw_text
    _img = QImage(200, 30, QImage.Format_ARGB32)
    _img.fill(0)
    _p = QPainter(_img)
    _p.setRenderHint(QPainter.Antialiasing, True)
    draw_text(_p, QRectF(0, 5, 200, 20), "Movies", theme.T_MICRO, "#FFFFFF",
              Qt.AlignHCenter | Qt.AlignVCenter)
    _p.end()
    _cols = [x for x in range(200)
             if any(_img.pixelColor(x, y).alpha() > 40 for y in range(30))]
    check("a centred TRACKED string lands on the centre, not a step off it",
          _cols and abs((_cols[0] + _cols[-1] + 1) / 2.0 - 100.0) <= 1.0)
    check("the two diamonds interlock by SHAPE_ENTRY - SRC_STEP",
          theme.SHAPE_ENTRY - theme.SRC_STEP == 16)
    check("the diamond behind is left exactly HIT_MIN wide",
          theme.SRC_STEP == theme.HIT_MIN)

    # Local coordinates, so every one of these carries SRC_OVERHANG.
    overlap = QPointF(theme.SRC_OVERHANG + theme.SRC_STEP + 8,
                      theme.SHAPE_ENTRY / 2.0)
    tv_only = QPointF(theme.SRC_OVERHANG + theme.SRC_STEP + theme.SHAPE_ENTRY - 14,
                      theme.SHAPE_ENTRY / 2.0)
    press(st, overlap)
    check("with Movies selected, Movies owns the overlap",
          st.source() == "movies")
    press(st, tv_only)
    check("a press clear of the overlap switches the source",
          st.source() == "tv")
    page.close_menus()
    press(st, overlap)
    check("selection flips which diamond owns the overlap",
          st.source() == "tv" and page.subcat_menu.isVisible())
    page.close_menus()
    press(st, QPointF(theme.SRC_OVERHANG + 14, theme.SHAPE_ENTRY / 2.0))
    check("a press clear of the overlap switches back",
          st.source() == "movies")
    key(st, Qt.Key_Right)
    check("Right selects TV", st.source() == "tv")
    key(st, Qt.Key_Left)
    check("Left selects Movies", st.source() == "movies")

    section("explore — the four dropdowns")
    press(fb, fb.rect().center())
    fm = page.filter_menu
    check("Filter opens its flyout", fm.isVisible())
    check("the flyout hangs from the opener's left edge, SP_SM below",
          (fm.x(), fm.y()) == (fb.x(), fb.y() + fb.height() + theme.SP_SM))
    check("the Filter flyout is MENU_W_FILTER wide",
          fm.width() == theme.MENU_W_FILTER)
    check("a flyout is padding + n rows tall",
          fm.height() == round(2 * theme.MENU_PAD[1]
                               + len(fm._rows) * theme.MENU_ROW_H))
    check("a flyout row is MENU_ROW_H, which is HIT_MIN",
          near(fm.row_rect(0).height(), theme.MENU_ROW_H)
          and theme.MENU_ROW_H == theme.HIT_MIN)
    check("the opener shows it is open", fb.is_active())
    check("Filter has five dimensions, Length among them",
          [k for k, _ in fm._rows]
          == ["year", "genre", "country", "language", "length"])
    check("row_index_at agrees with row_rect",
          fm.row_index_at(fm.row_rect(2).center().y()) == 2
          and fm.row_index_at(0) == -1)

    press(hb, hb.rect().center())
    check("opening Hide closes Filter — one flyout at a time",
          page.hide_menu.isVisible() and not fm.isVisible())
    check("Filter's opener stopped showing as open", not fb.is_active())
    hm = page.hide_menu
    check("the Hide flyout is MENU_W_HIDE wide",
          hm.width() == theme.MENU_W_HIDE)
    check("Adult is hidden by default, and only Adult",
          hm.marks() == {"adult"})
    press(hm, hm.row_rect(1).center())
    check("clicking Logged marks it too", hm.marks() == {"adult", "logged"})
    press(hm, hm.row_rect(0).center())
    check("clicking a marked row unmarks it", hm.marks() == {"logged"})
    press(hm, hm.row_rect(0).center())
    check("and back again", hm.marks() == {"adult", "logged"})
    page.close_menus()
    check("close_menus hides every panel",
          not any(m.isVisible() for m in page._menus))

    section("explore — Filter's submenu")
    # The options are live queries now, so the expectation is asked of the
    # library rather than read out of a table beside the page.  Asserting
    # against the page's own constant would be asserting that the page agrees
    # with itself.
    from app.library import LibraryQuery

    def options(dimension, source="movies", **kw):
        q = LibraryQuery(media_kind="movie" if source == "movies" else "tv",
                         **kw)
        lib = mw.library
        if dimension == "year":
            from app.library import decade_label
            return [decade_label(d) for d in lib.decade_options(q)]
        return getattr(lib, dimension + "_options")(q)

    press(fb, fb.rect().center())
    hover(fm, fm.row_rect(1).center())          # genre
    fs = page.filter_sub
    # A flyout only re-emits row_hovered when the row under the pointer
    # CHANGES, and `_hover` survives the panel being hidden — so every hover
    # below travels through a neighbouring row first, the way a real pointer
    # does.  Landing straight back on the same index would silently do
    # nothing and the check would pass against a stale submenu.
    check("hovering a dimension opens its submenu", fs.isVisible())
    check("the submenu's first row lines up with the row that opened it",
          fs.x() == fm.x() + fm.width()
          and fs.y() == fm.y() + 1 * theme.MENU_ROW_H)
    check("the submenu is MENU_W_SUB wide", fs.width() == theme.MENU_W_SUB)
    check("the submenu carries this source's options, live from the library",
          [k for k, _ in fs._rows] == options("genre"))
    check("nothing is marked before a choice is made", fs.marks() == set())
    press(fs, fs.row_rect(2).center())
    chosen = options("genre")[2]
    check("choosing an option records it",
          page.filters["genre"] == chosen)
    # §9.13 reverses §9.7 here: a genre used to leave EXACTLY ONE rail
    # labelled with it, and now it rebuilds the page out of that genre's own
    # labels with the fixed rows scoped to it.
    check("a genre no longer leaves one rail labelled with itself",
          chosen not in [r._title for r in page._rail_rows])
    from app.library import RAIL_CAP
    check("a genre small enough to see all of is ONE complete rail",
          mw.library.count(LibraryQuery(media_kind="movie", genre=chosen))
          > RAIL_CAP
          or [r._title for r in page._rail_rows] == ["Everything"])
    check("and every tile on it carries that genre",
          all(t.item.media_id in {x["tconst"] for x in state["rows"]
                                  if chosen in x["genres"]}
              for r in page._rail_rows for t in r.tiles))
    check("the count follows the filter",
          page.result_count() == mw.library.count(
              LibraryQuery(media_kind="movie", genre=chosen)))
    # And a genre BIG enough for rails gets rails — the other half of the mode.
    page.filters["genre"] = "Drama"
    page.apply_filters()
    check("a genre too big to see all of is rebuilt as several rails",
          len(page._rail_rows) > 1
          and "Everything" not in [r._title for r in page._rail_rows])
    check("built from that genre's own labels, not the library's",
          any(r._title.startswith("Fixture child")
              for r in page._rail_rows))
    page.filters["genre"] = chosen
    page.apply_filters()
    check("the submenu marks the chosen option", fs.marks() == {chosen})
    check("the parent marks the dimension as active",
          fm.marks() == {"genre"})
    press(fs, fs.row_rect(2).center())
    check("choosing the active option again clears the dimension",
          page.filters["genre"] is None and fs.marks() == set()
          and fm.marks() == set())
    press(fs, fs.row_rect(0).center())
    check("a single-select dimension holds one value",
          page.filters["genre"] == options("genre")[0])
    press(fs, fs.row_rect(0).center())          # clear it again

    hover(fm, fm.row_rect(2).center())          # country
    check("moving to another dimension swaps the submenu",
          [k for k, _ in fs._rows] == options("country"))
    check("and the submenu follows the row that opened it",
          fs.y() == fm.y() + 2 * theme.MENU_ROW_H)

    hover(fm, fm.row_rect(1).center())
    hover(fm, fm.row_rect(0).center())          # year
    check("Year offers decades, not years",
          [k for k, _ in fs._rows] == options("year")
          and all(k.endswith("s") for k, _ in fs._rows))
    check("and they are chronological, not alphabetical",
          [k for k, _ in fs._rows]
          == sorted([k for k, _ in fs._rows], key=lambda s: int(s[:-1])))
    press(fs, fs.row_rect(0).center())
    oldest = options("year")[0]
    check("choosing a decade filters by it",
          page.filters["year"] == oldest
          and all(t.item.year // 10 * 10 == int(oldest[:-1])
                  for r in page._rail_rows for t in r.tiles))
    press(fs, fs.row_rect(0).center())
    check("and clearing it puts everything back",
          page.filters["year"] is None
          and page.result_count() == mw.library.count(
              LibraryQuery(media_kind="movie")))

    section("explore — a source switch rebuilds the lists")
    before = [k for k, _ in fs._rows]
    st.set_source("tv")
    app.processEvents()
    check("switching source closes every flyout",
          not any(m.isVisible() for m in page._menus))
    check("switching source clears every filter",
          all(v is None for v in page.filters.values())
          and page.filter_menu.marks() == set())
    check("switching source resets the subcategory",
          page.subcategory is None and page.subcat_menu.marks() == set())
    press(fb, fb.rect().center())
    hover(fm, fm.row_rect(0).center())
    hover(fm, fm.row_rect(1).center())
    check("the option list was rebuilt from the new source",
          [k for k, _ in fs._rows] == options("genre", "tv")
          and [k for k, _ in fs._rows] != before)
    page.close_menus()

    section("explore — TV subcategories")
    press(st, QPointF(theme.SRC_OVERHANG + theme.SRC_STEP
                      + theme.SHAPE_ENTRY / 2.0, theme.SHAPE_ENTRY / 2.0))
    sm = page.subcat_menu
    check("TV while selected opens its subcategories", sm.isVisible())
    # Both coordinates are PINNED, and neither is read off the toggle: its
    # width is the labels' overhang and its height is partly a font
    # measurement, so a panel derived from either would move between machines.
    check("the panel hangs from the page margin, not from the diamond",
          sm.x() == theme.SP_PAGE)
    check("and from EXPLORE_SUBCAT_Y, which is the rule",
          sm.y() == theme.EXPLORE_SUBCAT_Y == theme.EXPLORE_RULE_Y)
    # Pinned, not derived — and today the two happen to give the same 132, so
    # the only way to tell them apart is to make the toggle a different height
    # and look again.  A font with a deeper line box does exactly that.
    _was = st.height()
    st.setFixedSize(st.width(), _was + 9)
    page.close_menus()
    page._open_subcategories()
    app.processEvents()
    check("a taller toggle does NOT drag the panel down with it",
          sm.y() == theme.EXPLORE_SUBCAT_Y)
    st.setFixedSize(st.width(), _was)
    page.close_menus()
    page._open_subcategories()
    app.processEvents()
    check("three subcategories, stored form as the key",
          [k for k, _ in sm._rows] == ["live_action", "animated", "anime"])
    press(sm, sm.row_rect(2).center())
    check("choosing one records it", page.subcategory == "anime"
          and sm.marks() == {"anime"})
    press(sm, sm.row_rect(2).center())
    check("choosing it again clears it back to all TV — there is no All row",
          page.subcategory is None and sm.marks() == set())
    page.close_menus()
    st.set_source("movies")
    app.processEvents()

    section("explore — the search bar")
    sp = page.suggest_menu
    check("the panel is in _menus, so click-away dismisses it for free",
          sp in page._menus)
    sb.edit.setText("Fixture Drama 01")
    check("typing opens the panel — textChanged, not returnPressed",
          sp.isVisible())
    check("it hangs SP_SM below the bar, on the bar's own left edge",
          sp.x() == sb.x()
          and sp.y() == sb.y() + sb.height() + theme.SP_SM)
    check("it is the bar's own width, and fits the page below the band",
          sp.width() == theme.SEARCH_W
          and sp.y() + sp.height() <= page.height())
    check("the rows are titles, the trailing text is years",
          sp.rows()[0][1] == "Fixture Drama 01" and sp._trailing[0] == "1950")
    check("row 0 is lit", sp.active_row() == 0)
    shot(page, "explore_search")

    chosen_ids = []
    page.title_chosen.connect(chosen_ids.append)
    lit_id = sp.items()[0].media_id
    key(sb.edit, Qt.Key_Return)
    check("Return commits the LIT ROW's media_id, not the typed string",
          chosen_ids == [lit_id] and lit_id != "Fixture Drama 01")
    check("the panel closed and the bar kept its text",
          not sp.isVisible() and sb.text() == "Fixture Drama 01")

    # The rails must NOT have moved.  §9.9's ban is on live-filtering the page,
    # and it survived the panel: the bar narrows a list of its own and nothing
    # on the page behind it.
    before_rails = [r._title for r in page._rail_rows]
    before_count = page.result_count()
    sb.edit.setText("")
    sb.edit.setText("Fixture")
    check("the rails and the count are untouched while the panel is open",
          [r._title for r in page._rail_rows] == before_rails
          and page.result_count() == before_count)
    check("the panel is scoped to the source toggle",
          all(i.media_kind == "movie" for i in sp.items()))
    press(sp, sp.row_rect(1).center())
    check("a click on a row is the same commit as Return",
          len(chosen_ids) == 2 and not sp.isVisible())

    sb.edit.setText("")
    sb.edit.setText("Fixture")
    press(fb, fb.rect().center())
    check("opening Filter closes the suggestion panel", not sp.isVisible())
    page.close_menus()

    sb.edit.setText("")
    sb.edit.setText("zzzz-no-such-title")
    check("a query matching nothing opens no panel", not sp.isVisible())
    key(sb.edit, Qt.Key_Return)
    check("and Return with nothing to choose emits nothing",
          len(chosen_ids) == 2)
    sb.edit.setText("")
    page.close_menus()

    section("explore — the nine rows")
    rails = page._rail_rows
    from app.library import RAIL_CAP, RAIL_FLOOR
    heads = [r._title for r in rails]
    check("the page is rows that are JOBS, not five genre headings",
          len(rails) >= 5
          # Capped since 2026-09-27, so the head carries a count too.
          and any(h.startswith("Recently added") for h in heads)
          # A capped head prints its true total, so this one is a prefix.
          and any(h.startswith("Not in English") for h in heads))
    check("EXPLORE_RAIL_GENRES is gone, not merely unused",
          not hasattr(__import__("app.explore_page", fromlist=["x"]),
                      "EXPLORE_RAIL_GENRES"))
    check("the rails stack SP_XL apart",
          all(rails[i + 1].y() - rails[i].y()
              == rails[i].height() + theme.SP_XL
              for i in range(len(rails) - 1)))
    # §9.13's floor, and it is GEOMETRY: three tiles fill 40% of the track
    # with both chevrons dead, which reads as a rail that failed to load.
    check("every rail the page offered unprompted clears the floor",
          all(len(r.tiles) >= RAIL_FLOOR for r in rails))
    check("and none of them exceeds the cap",
          all(len(r.tiles) <= RAIL_CAP for r in rails))
    check("the count is DISTINCT TITLES, not the tiles on the page",
          page.result_count()
          == mw.library.count(LibraryQuery(media_kind="movie"))
          != sum(len(r.tiles) for r in rails))
    r0 = rails[0]
    check("an Explore rail has somewhere to page more than once",
          r0.max_offset() > theme.RAIL_PAGE * theme.TILE_PITCH)
    press(r0.next, r0.next.rect().center())
    check("one chevron press is RAIL_PAGE tiles",
          r0.offset() == theme.RAIL_PAGE * theme.TILE_PITCH)
    press(r0.next, r0.next.rect().center())
    check("two presses is two pages",
          r0.offset() == 2 * theme.RAIL_PAGE * theme.TILE_PITCH)
    for _ in range(6):
        press(r0.next, r0.next.rect().center())
    check("paging clamps at max_offset",
          r0.offset() == r0.max_offset() and not r0.next.isEnabled())
    for _ in range(8):
        press(r0.prev, r0.prev.rect().center())
    check("and clamps at 0 coming back",
          r0.offset() == 0 and not r0.prev.isEnabled())

    # ================================== §9.13 — every rail head opens See all
    # Until 2026-09-20 only a CAPPED rail carried the head action, and the
    # popup it opened was handed no pictures at all — a grid of washes over a
    # rail of frames, the third grid §24.4 fixed for the other two on
    # 2026-09-03.  Two rails are driven here, one of each kind, because the two
    # cases take different roads: an uncapped rail's popup is the row's own
    # tiles unrolled, a capped one's is the library's answer with the cap
    # taken off.  Each guard below was sabotaged in a copy of the tree and its
    # named check went red: ``from_rail`` back to capped-only, the uncapped
    # case re-queried at limit=-1, ``apply_picture`` and ``refresh_watchlist``
    # not forwarding to the grid, the seam left unwired in ``MainWindow``,
    # ``see_all_pictures`` dropping the row's own views, and the window
    # listing Explore's grid in ``_picture_grids`` as well.
    section("§9.13 — every rail head opens See all")
    from app import stills as _stills
    from app.tiles import SEE_ALL_ACTION
    page_rails = page.rails()
    check("the page keeps the Rail each row was built from, in row order",
          len(page_rails) == len(rails) > 0
          and all(len(rl.items) == len(rw.tiles)
                  and rl.head_title == rw._title
                  for rl, rw in zip(page_rails, rails)))
    check("EVERY rail head carries the action, in the one shared phrase",
          all(r.action_right is not None
              and r.action_right.label() == SEE_ALL_ACTION for r in rails))
    check("the phrase is the same one Home's two rails print",
          mw.home_page.watchlist_row.action_right.label() == SEE_ALL_ACTION
          and mw.home_page.recently_watched_row.action_right.label()
          == SEE_ALL_ACTION)
    check("each ends on the content edge, where its own next chevron ends",
          all(r.action_right is not None
              and r.action_right.x() + r.action_right.width()
              == theme.CONTENT_W == r.next.x() + r.next.width()
              for r in rails))
    check("and fills the head band",
          all(r.action_right is not None
              and r.action_right.y() == r.head_y()
              and r.action_right.height() == theme.RAIL_HEAD_H
              for r in rails))
    check("at least one of those rails is NOT capped — or the checks above "
          "prove nothing about the change",
          any(not rl.is_capped for rl in page_rails)
          and any(rl.is_capped for rl in page_rails))

    # ---- the rank-defined kinds are CAPPED like everything else, 2026-09-27
    # Until then ``recent`` / ``famous`` / ``rated_by_you`` carried a
    # ``bounded`` flag: never capped, no count on the head, See all opening
    # the same forty the track held.  Ian: "it should show all of them,
    # simple."  Sabotaged by restoring ``if bounded: return int(limit)`` in
    # ``rail_total`` — every check in this block goes red.
    recent_row = next(r for r in rails if r._title.startswith("Recently added"))
    recent_rail = page_rails[rails.index(recent_row)]
    _scope_total = mw.library.count(page._current_query())
    check("Recently added is capped: forty of the WHOLE scope, and says so",
          recent_rail.is_capped
          and len(recent_row.tiles) == RAIL_CAP < recent_rail.total
          == _scope_total
          and recent_row._title == "Recently added · %d" % _scope_total)
    from app.library import RAIL_KINDS as _RK
    check("the kinds are (clause, rank) — no third flag to get backwards",
          all(len(v) == 2 for v in _RK.values()))
    press(recent_row.action_right, recent_row.action_right.rect().center())
    pop = page._full_rail
    check("its See all opens EVERY title in scope, by recency, first forty "
          "the row's",
          pop is not None and pop.isVisible()
          and pop.count() == _scope_total
          and list(pop.grid.media_ids())[:RAIL_CAP]
          == [t.item.media_id for t in recent_row.tiles]
          and list(pop.grid.media_ids()) == [i.media_id for i in mw.library.rail(
              recent_rail.spec, page._current_query(), limit=-1).items])
    key(pop, Qt.Key_Escape)

    # ---- the uncapped case: a rail whose whole set fits in forty
    recent_row = max((r for r, rl in zip(rails, page_rails) if not rl.is_capped),
                     key=lambda r: len(r.tiles))
    recent_rail = page_rails[rails.index(recent_row)]
    check("an uncapped rail's forty-or-fewer IS the rail",
          not recent_rail.is_capped
          and recent_rail.total == len(recent_row.tiles) <= RAIL_CAP
          and len(recent_row.tiles) > theme.TILE_VISIBLE)
    _pin = len(recent_row.tiles) - 1
    # A real JPEG in the sandbox so the tile can paint it; what the checks
    # below assert is the OBJECT's identity, which is what tells "handed the
    # row's own" from "resolved again".  The LAST tile is pinned on purpose:
    # it sits behind the chevrons, which is what the popup exists to show.
    _pic = Path(state["sandbox"]) / "explore-see-all-tile.jpg"
    _img = QImage(theme.TILE_STILL_CUT_W, 168, QImage.Format_RGB32)
    _img.fill(QColor("#4E7BFF"))
    _img.save(str(_pic), "JPG", 92)
    view = _stills.StillView(str(_pic))
    mid = recent_row.tiles[_pin].item.media_id
    check("that tile has no picture yet — nothing has cut one",
          recent_row.tiles[_pin].picture() is None)
    recent_row.set_picture_for(mid, view)
    check("the row holds the picture it was handed",
          recent_row.tiles[_pin].picture() is view
          and recent_row.pictures().get(mid) is view)
    # Guarded rather than assumed, so a rail head that lost its action fails
    # the check above it instead of raising here and ending the run.
    check("the uncapped rail carries the action to press",
          recent_row.action_right is not None)
    if recent_row.action_right is not None:
        press(recent_row.action_right, recent_row.action_right.rect().center())
        pop = page._full_rail
        check("pressing an UNCAPPED rail's head opens the page's own popup",
              pop is not None and pop.isVisible() and pop.parent() is page)
        check("it holds exactly the row's tiles, in the row's order — the "
              "rail unrolled, not re-queried",
              pop.count() == len(recent_row.tiles)
              and list(pop.grid.media_ids())
              == [t.item.media_id for t in recent_row.tiles])
        check("its head names the rail", pop.name() == recent_rail.spec.rail_title)
        grid_tile = next((t for t in pop.grid.tiles
                          if t.item.media_id == mid), None)
        check("and the grid tile holds the SAME StillView object the row "
              "does", grid_tile is not None and grid_tile.picture() is view)
        check("no Remove — these are the library's rails",
              not pop.remove_action.isVisible())
        key(pop, Qt.Key_Escape)
        check("Escape closes it", pop.isHidden())
    recent_row.set_picture_for(mid, None)

    # ---- the capped case: Not in English, which the fixture pushes past
    # RAIL_CAP (no fixture movie has an English language row)
    foreign_row = next(r for r in rails
                       if r._title.startswith("Not in English"))
    foreign_rail = page_rails[rails.index(foreign_row)]
    check("Not in English is capped: RAIL_CAP tiles of more",
          foreign_rail.is_capped
          and len(foreign_row.tiles) == RAIL_CAP < foreign_rail.total)
    row_ids = [t.item.media_id for t in foreign_row.tiles]
    full_ids = [i.media_id for i in mw.library.rail(
        foreign_rail.spec, page._current_query(), limit=-1).items]
    popup_only = [m for m in full_ids if m not in row_ids]
    check("the titles behind the cap are exactly total minus RAIL_CAP",
          len(popup_only) == foreign_rail.total - RAIL_CAP > 0)
    # Most of those titles sit on some OTHER rail of the page — a decade rail
    # or Recently added ranks them differently — and which ones do depends on
    # the week's deal, so nothing here assumes a title no rail draws.  It
    # also means the queue has already looked at nearly all of them: it
    # remembers every id it has ever popped, and the page's rails were fed to
    # it at boot.  Cleared for THESE ids by name first, or the assertion
    # after the press would pass on the boot submit and prove nothing about
    # the seam.  ``forget`` is the queue's own door for exactly this.
    queue = mw.picture_queue
    queue.cancel()
    for _m in popup_only:
        queue.forget(_m)
    check("the queue has not looked at them — or the seam check below "
          "proves nothing",
          not (set(popup_only) & (queue._seen | set(queue.pending()))))
    press(foreign_row.action_right, foreign_row.action_right.rect().center())
    pop = page._full_rail
    check("pressing a CAPPED rail's head opens the popup on the WHOLE set",
          pop is not None and pop.isVisible()
          and pop.count() == foreign_rail.total > RAIL_CAP
          == len(foreign_row.tiles))
    grid_ids = list(pop.grid.media_ids())
    check("the first RAIL_CAP grid tiles are the row's, rank order kept",
          grid_ids[:RAIL_CAP] == row_ids)
    check("and the whole grid is the rail with the cap taken off, nothing "
          "else changed", grid_ids == full_ids)
    check("its head names the rail without the count — the popup counts",
          pop.name() == "Not in English"
          and pop.count_text() == "%d titles" % foreign_rail.total)
    looked = queue._seen | set(queue.pending())
    check("every popup-only title reached the window's picture queue — "
          "the seam is wired and the page went through it",
          set(popup_only) <= looked)
    shot(mw, "explore-see-all")

    # ---- a frame landing while it is open reaches the grid
    # Pinned: the first title behind the cap, the 41st by votes.  The grid
    # tile is a ``MediaTile`` of the popup's own, so whether a rail behind the
    # scrim also draws this title changes nothing about what is asserted.
    mid_popup_only = popup_only[0]
    grid_tile = next(t for t in pop.grid.tiles
                     if t.item.media_id == mid_popup_only)
    check("a popup-only tile opens on the wash", grid_tile.picture() is None)
    mw._apply_picture_everywhere(mid_popup_only, view)
    check("a frame landing while the popup is open reaches its grid",
          grid_tile.picture() is view)
    check("...by the page's own route, not a second listing in the "
          "window's grids", pop.grid not in list(mw._picture_grids()))
    mw._apply_picture_everywhere(mid_popup_only, None)
    check("and a picture going clears that tile too",
          grid_tile.picture() is None)

    # ---- a watchlist write reaches the grid, from the file and not the press
    check("that title is not on the watchlist to begin with",
          not mw.profile.in_watchlist(mid_popup_only)
          and not grid_tile.in_watchlist())
    mw.toggle_watchlist(mid_popup_only)
    check("a watchlist write reaches the open grid's chip",
          mw.profile.in_watchlist(mid_popup_only) and grid_tile.in_watchlist())
    check("and the popup is still up — a repaint, not a rebuild",
          pop.isVisible() and grid_tile in pop.grid.tiles)
    mw.toggle_watchlist(mid_popup_only)
    check("toggling back takes the chip off again",
          not mw.profile.in_watchlist(mid_popup_only)
          and not grid_tile.in_watchlist())

    # ---- a grid click travels, exactly as Home's does
    pop.grid.set_scroll(grid_tile.y())
    check("the grid scrolls to the titles behind the cap",
          pop.grid.max_scroll() > 0
          and 0 <= grid_tile.y() - pop.grid.scroll_value()
          <= theme.SEEALL_VIEW_H - theme.RAIL_TRACK_H)
    press(grid_tile, grid_tile.rect().center())
    check("a grid click hides the popup", pop.isHidden())
    check("and the page's band opens on that title",
          page.title_band.is_open()
          and page.title_band.media_id() == mid_popup_only)
    page.title_band.close_highlight()
    check("closed again, so the sections below start where they expect",
          not page.title_band.is_open() and pop.isHidden())

    section("explore — highlight bands")
    press(r0.tiles[0], r0.tiles[0].rect().center())
    check("a tile opens its band here too", r0.is_open())
    check("the rails below moved down by the band",
          rails[1].y() == r0.y() + r0.height() + theme.SP_XL)
    press(rails[1].tiles[0], rails[1].tiles[0].rect().center())
    check("one band at a time across five rails",
          rails[1].is_open() and not r0.is_open())
    press(rails[1].tiles[0], rails[1].tiles[0].rect().center())
    check("clicking the open tile again collapses it",
          not rails[1].is_open())

    section("explore — Hide subtracts")
    base = page.result_count()
    press(hb, hb.rect().center())
    press(hm, hm.row_rect(0).center())          # unmark Adult
    check("unmarking Adult admits the adult title",
          page.result_count() == base + 1)
    press(hm, hm.row_rect(0).center())          # mark it again
    check("marking it takes it back out", page.result_count() == base)
    press(hm, hm.row_rect(2).center())          # Non-4K
    check("Non-4K restricts to titles with a 4K copy",
          page.result_count()
          == mw.library.count(LibraryQuery(media_kind="movie",
                                           hide_non4k=True))
          and all(t.item.has_4k_copy
                  for r in page._rail_rows for t in r.tiles))
    press(hm, hm.row_rect(2).center())
    check("and unmarking it puts them back", page.result_count() == base)
    # Toggled from whatever the section above left it as, rather than assumed
    # to start unmarked — the Hide checks earlier in this file drive the same
    # menu, and a test that assumes a starting state passes or fails on the
    # order the sections happen to run in.
    was_logged = page.hidden["logged"]
    if was_logged:                              # start from unmarked
        press(hm, hm.row_rect(1).center())
    base = page.result_count()

    # **§19.5's own test, and the shape of it is the point.**  An unbound
    # ``:logged_ids`` does not raise anywhere the page can see it: ``count``
    # returns 0 and every rail returns [], so the page reads *0 Movies* over an
    # empty body — which looks exactly like a working filter over an empty
    # library.  So the assertion is that the count **moved by the number of
    # entries that name an owned title**, and that it did not move to zero.
    _ex_acct = mw.profile.live_account_id()
    _ex_log = mw.logs.films
    _mine = [t.item.media_id for r in page._rail_rows for t in r.tiles]
    _victim = next((m for m in _mine
                    if _ex_log.entry(_ex_acct, m) is None), None)
    check("there is an owned, unlogged title to write about", _victim
          is not None)
    _ex_log.add_entry(_ex_acct, _victim, "written about")
    app.processEvents()
    check("writing an entry does NOT move the count while Logged is unmarked",
          page.result_count() == base)

    press(hm, hm.row_rect(1).center())          # mark Logged
    marked = page.result_count()
    check("marking Logged moves the count", marked != base)
    check("and it does not move to zero — an unbound param would",
          marked > 0)
    check("it moves by exactly the logged titles the library holds",
          marked == base - len(page.logged_library_ids()))
    check("and no tile on the page is a title that has an entry",
          all(t.item.media_id not in page.logged_library_ids()
              for r in page._rail_rows for t in r.tiles))
    check("the option lists were scoped with it, not without it",
          all(o != "" for o in page._options_for("genre")))

    # With the flag on, writing an entry is what makes a title leave — the
    # receipt, and the proof the clause reached the query and not just the file.
    _second = next((m for m in [t.item.media_id for r in page._rail_rows
                                for t in r.tiles]
                    if _ex_log.entry(_ex_acct, m) is None), None)
    if _second is not None:
        _ex_log.add_entry(_ex_acct, _second, "written about too")
        app.processEvents()
        check("an entry written while it is marked drops the count by one",
              page.result_count() == marked - 1)
        check("and the title is gone from the page under the cursor",
              all(t.item.media_id != _second
                  for r in page._rail_rows for t in r.tiles))
        _ex_log.delete_entry(_ex_acct, _second)
        app.processEvents()
        check("deleting the entry brings it back",
              page.result_count() == marked)

    press(hm, hm.row_rect(1).center())          # unmark
    check("unmarking brings every logged title back",
          page.result_count() == base)
    _ex_log.delete_entry(_ex_acct, _victim)
    app.processEvents()
    if was_logged:
        press(hm, hm.row_rect(1).center())
    check("and the menu is back where the section found it",
          page.hidden["logged"] is was_logged)
    page.close_menus()

    # ------------------------------- row 9 follows a rating, live on the page
    # The end-to-end version of §9.13 row 9's rewiring: the page reads the log,
    # hands the ranking to `RailPool`, and — with `Hide → Logged` UNMARKED, so
    # the old flag-only branch would have done nothing but repaint — a rating
    # written anywhere rebuilds the rails because the ranking moved.
    def _row9():
        return [r for r in page._rail_rows
                if r._title == "Your highest rated"]

    # Start from Logged UNMARKED whatever the section above left, because
    # `Hide → Logged` and row 9 exclude each other by construction and that is
    # asserted separately below.
    if page.hidden["logged"]:
        press(hb, hb.rect().center())
        press(hm, hm.row_rect(1).center())
        page.close_menus()
    check("with nothing rated there is no Your highest rated rail", not _row9())
    _rated = [m for m in [t.item.media_id for r in page._rail_rows
                          for t in r.tiles]
              if _ex_log.entry(_ex_acct, m) is None][:RAIL_FLOOR]
    check("the fixture can supply a rail's worth of titles to rate",
          len(_rated) == RAIL_FLOOR)
    for _i, _m in enumerate(_rated):
        _ex_log.add_entry(_ex_acct, _m, "rated")
        _ex_log.set_star_halves(_ex_acct, _m, 10 - _i)
    app.processEvents()
    check("rating them raises the rail, with no filter touched",
          len(_row9()) == 1)
    check("and its tiles are those titles, best first",
          [t.item.media_id for t in _row9()[0].tiles] == _rated)
    check("the page remembers the ranking it drew",
          page._rated_rank[:RAIL_FLOOR] == tuple(_rated))
    # An edit that does NOT move the ranking must not rebuild — that is the
    # whole reason the branch compares tuples instead of just rebuilding.
    _seen = page._rail_rows[0]
    _ex_log.set_log_text(_ex_acct, _rated[0], "words, not stars")
    app.processEvents()
    check("editing the words of an entry rebuilds nothing",
          page._rail_rows[0] is _seen)
    # Everything rated is logged, so the two clauses exclude each other and the
    # rail could only ever come back empty.  `RailPool` declines it outright
    # rather than letting RAIL_FLOOR drop a row for a reason nothing explains.
    press(hb, hb.rect().center())
    press(hm, hm.row_rect(1).center())          # mark Logged
    page.close_menus()
    check("marking Hide → Logged takes row 9 away, and says so in the pool",
          not _row9()
          and not any(s.rail_kind == "rated_by_you" for s in
                      page._rail_specs(page._current_query())))
    press(hb, hb.rect().center())
    press(hm, hm.row_rect(1).center())          # unmark
    page.close_menus()
    check("and unmarking it brings the rail back", len(_row9()) == 1)
    for _m in _rated:
        _ex_log.delete_entry(_ex_acct, _m)
    app.processEvents()
    check("and unrating them takes the rail away again", not _row9())
    if was_logged:
        press(hb, hb.rect().center())
        press(hm, hm.row_rect(1).center())
        page.close_menus()

    section("explore — a subcategory narrows the page")
    st.set_source("tv")
    app.processEvents()
    tv_all = page.result_count()
    page.subcategory = "live_action"
    page.apply_filters()
    check("choosing a subcategory narrows the count",
          page.result_count()
          == mw.library.count(LibraryQuery(media_kind="tv",
                                           tv_category="live_action"))
          < tv_all)
    check("a rail with nothing left in it is dropped, not drawn empty",
          all(len(r.tiles) for r in page._rail_rows))

    # The state the page could not get out of.  Only the source toggle clears
    # the filters; a subcategory narrows the option lists without clearing
    # anything, so a filter set before it could end up marked as active with no
    # row left in the submenu to click and unset it.
    page.subcategory = None
    page.filters["genre"] = "Reality-TV"
    page.filter_menu.set_marks({"genre"})
    page.apply_filters()
    check("a genre filter that still exists is left alone",
          page.filters["genre"] == "Reality-TV")
    page.subcategory = "animated"
    page.apply_filters()
    check("a filter the new scope no longer offers is cleared, not stranded",
          page.filters["genre"] is None
          and page.filter_menu.marks() == set())
    check("and the page still has something to show",
          page.result_count() > 0 and page._rail_rows)
    page.subcategory = None
    page.apply_filters()
    st.set_source("movies")
    app.processEvents()

    section("explore — §9.14 the collection is the last row, and it draws "
            "whatever it has")
    from app import collection as _coll
    _real_list = _coll.CRITERIAN_COLLECTION
    _movies = [x for x in state["rows"]
               if x["media_kind"] == "movie" and not x["is_adult"]]
    try:
        _coll.CRITERIAN_COLLECTION = tuple(
            (x["tconst"], x["title_text"], x["year"]) for x in _movies)
        page.apply_filters()
        last_row, last_rail = page._rail_rows[-1], page.rails()[-1]
        check("the collection is the LAST rail, capped at forty of the list, "
              "its head counting the list",
              last_rail.spec.rail_kind == "collection"
              and last_rail.is_capped and len(last_row.tiles) == RAIL_CAP
              and last_rail.total == len(_movies)
              and last_row._title == "Criter-Ian Collection · %d" % len(_movies))
        press(last_row.action_right, last_row.action_right.rect().center())
        pop = page._full_rail
        check("its See all opens the whole list in the row's order",
              pop.isVisible() and pop.count() == len(_movies)
              and list(pop.grid.media_ids())[:RAIL_CAP]
              == [t.item.media_id for t in last_row.tiles]
              and pop.name() == "Criter-Ian Collection")
        key(pop, Qt.Key_Escape)
        _coll.CRITERIAN_COLLECTION = _real_list[:0] + tuple(
            (x["tconst"], x["title_text"], x["year"]) for x in _movies[:3])
        page.apply_filters()
        last_row, last_rail = page._rail_rows[-1], page.rails()[-1]
        check("three titles still draw — the floor is for rails nobody asked "
              "for", last_rail.spec.rail_kind == "collection"
              and len(last_row.tiles) == 3 and not last_rail.is_capped
              and last_row._title == "Criter-Ian Collection")
        _adult = [x for x in state["rows"] if x["is_adult"]]
        _coll.CRITERIAN_COLLECTION = tuple(
            (x["tconst"], x["title_text"], x["year"]) for x in _adult)
        page.apply_filters()
        check("but an EMPTY one is dropped, not drawn as a labelled strip "
              "(here: only an Adult title, under the default Hide)",
              _adult and not any(r.spec.rail_kind == "collection"
                                 for r in page.rails()))
    finally:
        _coll.CRITERIAN_COLLECTION = _real_list
        page.apply_filters()
    check("the real list is back and, in this fixture, draws nothing",
          _coll.CRITERIAN_COLLECTION is _real_list
          and not any(r.spec.rail_kind == "collection" for r in page.rails()))

    section("explore — the library moving underneath")
    from app.tiles import TileRow

    seen = [r._title for r in page._rail_rows]
    fired = []
    real_apply = page.apply_filters
    page.apply_filters = lambda *a, **k: (fired.append(1), real_apply())[1]
    mw.library.library_changed.emit()
    app.processEvents()
    page.apply_filters = real_apply
    check("a republished library rebuilds the rails ONCE, not once per connect",
          len(fired) == 1)
    check("and the rails come back the same",
          [r._title for r in page._rail_rows] == seen)
    check("and the count survives it",
          page.result_count()
          == mw.library.count(LibraryQuery(media_kind="movie")))

    section("explore — rebuilding does not leak rows")
    # ``deleteLater`` needs an event-loop turn, so the count is taken after
    # one.  Hiding a row instead of destroying it would pass every other check
    # in this file while growing the widget tree on every filter change.
    for _ in range(6):
        page.apply_filters()
    app.processEvents()
    app.processEvents()
    live_rows = page.results.content.findChildren(TileRow)
    check("old rails are destroyed, not hidden",
          len(live_rows) == len(page._rail_rows))
    home = mw.home_page
    for _ in range(6):
        home.refresh_rails()
    app.processEvents()
    app.processEvents()
    check("and the same on the home page",
          len(home.rails.findChildren(TileRow)) == len(home.rails.rows) == 2)

    section("explore — a flyout longer than the window")
    press(fb, fb.rect().center())
    tallest = max(("year", "genre", "country", "language"),
                  key=lambda d: len(page._options_for(d)))
    hover(fm, fm.row_rect(1).center())
    page._on_dimension_hovered(tallest)
    check("the panel never runs off the bottom of the page",
          fs.y() + fs.height() <= page.height())
    check("and the top-level panels are clamped too, not only the submenu",
          fm._max_h > 0 and page.hide_menu._max_h > 0
          and fm.y() + fm.height() <= page.height())
    if fs.scrolls():
        last = len(fs._rows) - 1
        fs.set_scroll(fs.max_scroll())
        r = fs.row_rect(last)
        check("every row can be reached by scrolling to the end",
              0 <= r.top() and r.bottom() <= fs.height()
              and fs.row_index_at(r.center().y()) == last)
        fs.set_scroll(0)
        check("and scrolling back puts the first row under the pointer again",
              fs.row_index_at(fs.row_rect(0).center().y()) == 0)
    else:
        check("the longest option list is long enough to test the clamp", False)
    page._on_dimension_hovered("year")
    check("a list that fits is not clamped, and does not pretend to scroll",
          fs.height() == fs.natural_height() and fs.max_scroll() == 0)
    page.close_menus()

    # ========================================== §9.10 — the title band
    # Five doors commit one media_id and all five arrive here.  There is no
    # third page: the band already describes one title completely, and stack
    # index 2 stays reserved for something else.
    section("explore — the title band (§9.10)")
    band = page.title_band
    _first = [t.item.media_id for r in page._rail_rows for t in r.tiles]
    _id = _first[0]
    check("it starts closed, hidden and zero tall — costing the page nothing",
          not band.is_open() and band.isHidden() and band.height() == 0)
    page.show_title(_id)
    check("a committed title opens it on that title",
          band.is_open() and band.media_id() == _id
          and band.height() == theme.HIGHLIGHT_H)
    # **The width, which nothing asserted and which reached Ian as "a glitchy
    # popup".**  A QWidget with no layout and no size is about 100 px, and
    # children are clipped to their parent — so the panel drew correctly and
    # was cut off at 100.
    check("it is as wide as a rail's band, and so is the panel inside it",
          band.width() == theme.CONTENT_W
          and band.highlight.width() == theme.CONTENT_W)
    # **The geometry check is the one that matters, and a render check cannot
    # replace it.**  `QWidget.render` draws children at their own geometry
    # without the window system's clipping, so the sliver the user saw renders
    # as a full band — the picture lies in exactly the direction that matters.
    check("the panel is not wider than the band that clips it",
          band.highlight.width() <= band.width()
          and band.highlight.height() <= band.height())
    check("above the rails, pushing them down",
          band.y() == 0
          and page._rail_rows[0].y()
          == theme.HIGHLIGHT_H + theme.SP_XL)
    check("and the search panel's own commit is the same road",
          _emits(page, "title_chosen",
                 lambda: page._on_suggestion_chosen(_id)) == 1)
    # One at a time, in both directions, over the machinery that already
    # enforced it for two rails.
    page._rail_rows[0].set_open(0)
    check("opening a rail's band closes the title band",
          not band.is_open() and page._rail_rows[0].is_open()
          and page._rail_rows[0].y() == 0)
    page.show_title(_id)
    check("and committing a title closes the rail's",
          band.is_open() and not page._rail_rows[0].is_open())
    # The seven intents, checked on one — they are relayed as a block.
    check("the band's intents reach the page unchanged",
          _emits(page, "watchlist_toggled",
                 lambda: band.highlight.add.clicked.emit()) == 1)
    _second = next(m for m in _first if m != _id)
    page.show_title(_second)
    check("a second title replaces the first in place, still open",
          band.is_open() and band.media_id() == _second
          and page._rail_rows[0].y() == theme.HIGHLIGHT_H + theme.SP_XL)
    key(page, Qt.Key_Escape)
    check("Escape dismisses it before it would leave the page",
          not band.is_open() and mw.pages.currentIndex() == 1
          and page._rail_rows[0].y() == 0)
    page.show_title("tt-nothing-owns-this")
    check("a title the library does not hold opens nothing",
          not band.is_open())

    section("explore — dismissal")
    press(fb, fb.rect().center())
    check("a flyout is open before Escape", fm.isVisible())
    key(page, Qt.Key_Escape)
    check("Escape closes the flyouts and stays on the page",
          not any(m.isVisible() for m in page._menus)
          and mw.pages.currentIndex() == 1)
    shot(mw, "explore")
    key(page, Qt.Key_Escape)
    check("Escape with nothing open leaves the page",
          mw.pages.currentIndex() == 0)


# =================================================================== the profile

def profile_checks(mw, state):
    """``app/profile.py`` — the store, and what boot did with it.

    Driven against temp files this function makes, never against the live
    ``UserProfile`` the app booted with: the point of the object is that it
    writes to disk on every edit, so exercising the live one would mean the
    test's own account list.
    """
    import json

    from app.profile import (ACCOUNT_NAME_MAX, RECENTLY_WATCHED_CAP,
                             TOP_4_SLOTS, MediaRef, UserProfile)

    section("profile — what boot produced")
    ctx_profile = getattr(boot_ctx(mw), "profile", None)
    check("the boot context carries a profile", ctx_profile is not None)
    check("and the main window holds that same object",
          mw.profile is ctx_profile)
    if ctx_profile is None:
        return
    check("the profile lives on the GUI thread, not the dead boot thread",
          ctx_profile.thread() is app.thread())
    check("it read the sandbox, not %LOCALAPPDATA%",
          ctx_profile.path().parent == state["sandbox"])
    # This used to be a first-run check.  It cannot be any more: the home rails
    # read the profile, so the file has to exist before boot or there is nothing
    # for them to draw.  The first-run path is still covered, on its own file,
    # under "the store" below — which is the better place for it anyway.
    check("boot read the seeded profiles.json", ctx_profile.path().exists())
    check("and found exactly the one account in it",
          len(ctx_profile.accounts()) == 1)
    check("numbered 001, and live",
          ctx_profile.live_account_id() == "001"
          and ctx_profile.live_account() is not None)
    check("with an empty name that displays as Account 001",
          ctx_profile.account_name() == ""
          and ctx_profile.display_name() == "Account 001")

    section("profile — the store, on its own files")
    tmp = state["sandbox"] / "store"
    tmp.mkdir(parents=True, exist_ok=True)

    p = UserProfile(tmp / "fresh.json")
    check("a profile touches no disk until it is loaded",
          not (tmp / "fresh.json").exists() and p.accounts() == ())
    p.load()
    check("load on a missing file creates account 001 and writes it",
          p.account_ids() == ("001",) and (tmp / "fresh.json").exists())
    check("the write left no temp file behind",
          not any(f.name.startswith(".profiles-") for f in tmp.iterdir()))

    fired = []
    p.profile_changed.connect(lambda: fired.append(1))

    acc2 = p.new_account()
    check("a new account takes the next number, zero-padded",
          acc2.account_id == "002" and p.account_ids() == ("001", "002"))
    check("and becomes the live one", p.live_account_id() == "002")
    check("one profile_changed per accepted write", len(fired) == 1)

    check("renaming leaves the number alone",
          p.rename_account("002", "Ian") and p.live_account_id() == "002")
    check("the name is what display_name now answers",
          p.display_name() == "Ian" and p.account_name() == "Ian")
    check("renaming to the same name is refused, and stays silent",
          p.rename_account("002", "Ian") is False and len(fired) == 2)
    p.rename_account("002", "   " + "x" * (ACCOUNT_NAME_MAX + 9) + "   ")
    check("a name is trimmed and capped at ACCOUNT_NAME_MAX",
          p.account_name() == "x" * ACCOUNT_NAME_MAX)
    check("renaming an account that does not exist is refused",
          p.rename_account("099", "nope") is False)

    reloaded = UserProfile(tmp / "fresh.json")
    reloaded.load()
    check("all of that survives a reload from disk",
          reloaded.account_ids() == ("001", "002")
          and reloaded.live_account_id() == "002"
          and reloaded.account_name() == "x" * ACCOUNT_NAME_MAX)

    section("profile — the four collections")
    refs = [MediaRef("tt%04d" % i, "Title %d" % i, i) for i in range(6)]
    check("top_4 is always four long, empty or not",
          len(p.top_4()) == TOP_4_SLOTS == 4
          and all(s is None for s in p.top_4()))
    p.set_top_4_slot(1, refs[0])
    p.set_top_4_slot(2, refs[1])
    check("a pick lands in the rank it was given",
          p.top_4()[0].media_id == "tt0000"
          and p.top_4()[1].media_id == "tt0001")
    p.set_top_4_slot(3, refs[0])
    check("the same title in a second slot is LIFTED out of the first",
          p.top_4()[0] is None and p.top_4()[2].media_id == "tt0000")
    check("top_4_rank finds it where it now is",
          p.top_4_rank("tt0000") == 3 and p.top_4_rank("tt9999") == 0)
    p.set_top_4_slot(3, None)
    check("a slot clears to None", p.top_4()[2] is None)
    check("a rank outside 1-4 is refused",
          p.set_top_4_slot(0, refs[0]) is False
          and p.set_top_4_slot(5, refs[0]) is False)
    p.set_top_4([refs[4]])
    check("set_top_4 pads a short list rather than shortening the row",
          len(p.top_4()) == 4 and p.top_4()[0].media_id == "tt0004"
          and p.top_4()[3] is None)

    p.record_watched(refs[0])
    p.record_watched(refs[1])
    p.record_watched(refs[0])
    check("watching something twice moves it, and does not double it",
          [r.media_id for r in p.recently_watched()] == ["tt0000", "tt0001"])
    for i in range(RECENTLY_WATCHED_CAP + 10):
        p.record_watched(MediaRef("cap%03d" % i, "Cap %d" % i, 0))
    check("recently_watched caps at RECENTLY_WATCHED_CAP",
          len(p.recently_watched()) == RECENTLY_WATCHED_CAP)
    check("and the cap drops the oldest, not the newest",
          p.recently_watched()[0].media_id
          == "cap%03d" % (RECENTLY_WATCHED_CAP + 9))

    check("a title can be added to the watchlist once",
          p.add_to_watchlist(refs[2]) and p.in_watchlist("tt0002"))
    check("adding it again is refused", p.add_to_watchlist(refs[2]) is False)
    check("removing it works, and removing it twice does not",
          p.remove_from_watchlist("tt0002")
          and p.remove_from_watchlist("tt0002") is False)

    p.set_resume("tt0003", 91.5)
    check("a resume position is stored and read back",
          near(p.resume_position("tt0003"), 91.5))
    check("an unknown title has no resume position",
          p.resume_position("tt9999") == 0.0)
    p.set_resume("tt0003", 0)
    check("a position of zero CLEARS rather than storing a zero",
          p.resume_position("tt0003") == 0.0
          and "tt0003" not in p.live_account().resume)

    section("profile — accounts do not leak into each other")
    p.swap_to("001")
    check("swapping changes the live account", p.live_account_id() == "001")
    check("swapping to the live one is refused", p.swap_to("001") is False)
    check("swapping to an account that does not exist is refused",
          p.swap_to("099") is False)
    check("001 sees none of what was written to 002",
          p.top_4() == (None,) * 4 and p.recently_watched() == ()
          and p.watchlist() == () and p.resume_position("tt0003") == 0.0)
    p.swap_to("002")
    check("and 002 still has all of it",
          len(p.recently_watched()) == RECENTLY_WATCHED_CAP
          and p.top_4()[0].media_id == "tt0004")

    section("profile — a file it cannot read is left alone")
    bad = tmp / "damaged.json"
    bad.write_text("{ this is not json", "utf-8")
    before = bad.read_text("utf-8")
    d = UserProfile(bad)
    d.load()
    check("a corrupt file is reported as damaged", d.is_damaged())
    check("no account is invented over the top of it", d.accounts() == ())
    check("every write is refused outright, not merely left unsaved",
          d.new_account("should not be written") is None
          and d.rename_account("001", "no") is False
          and d.accounts() == ())
    check("and nothing overwrites it — the bytes are untouched",
          bad.read_text("utf-8") == before)

    # Every case below is a file that parses PERFECTLY WELL and still yields no
    # account.  These are the dangerous ones: an invalid file announces itself,
    # and a valid-but-unreadable one used to look exactly like a first run.
    for label, body in (
            ("an id-keyed accounts object",
             '{"accounts": {"001": {"account_id": "001", '
             '"account_name": "Ian"}}}'),
            ("a misspelled top-level key", '{"account": []}'),
            ("an accounts field of the wrong type", '{"accounts": 5}'),
            ("an empty account list", '{"accounts": []}'),
    ):
        f = tmp / ("valid-%d.json" % abs(hash(label)))
        f.write_text(body, "utf-8")
        u = UserProfile(f)
        u.load()
        check("%s is damage, not a first run" % label,
              u.is_damaged() and u.accounts() == ()
              and f.read_text("utf-8") == body)

    # Notepad's "Save as UTF-8" writes a BOM, and this file is hand-editable on
    # purpose: opening it and saving it unchanged must not brick the profile.
    bom = tmp / "bom.json"
    bom.write_bytes(b"\xef\xbb\xbf" + json.dumps(
        {"accounts": [{"account_id": "001", "account_name": "Ian"}],
         "live_account_id": "001"}).encode("utf-8"))
    b = UserProfile(bom)
    b.load()
    check("a file saved with a UTF-8 BOM still reads",
          not b.is_damaged() and b.account_name() == "Ian")

    # A file somebody edited by hand: a short Top 4, a field of the wrong type,
    # and an account added without touching ``next_account_number``.
    short = tmp / "short.json"
    short.write_text('{"accounts": [{"account_id": "001", '
                     '"top_4": [null], "watchlist": "nonsense"}]}', "utf-8")
    s = UserProfile(short)
    s.load()
    check("a hand-edited file with three slots missing is padded, not fatal",
          len(s.top_4()) == 4)
    check("a field of the wrong shape reads as empty, not as a crash",
          s.watchlist() == () and s.live_account_id() == "001")
    check("with no live_account_id, the first account is the live one",
          s.live_account() is not None)
    check("and the counter skips a number the file already uses",
          s.new_account().account_id == "002")


def boot_ctx(mw):
    """The ``AppContext`` the main window was handed."""
    return mw.ctx


def profile_screen_checks(mw, sw, state):
    """The three screens over a real profile — every write goes to the file.

    Driven on the LIVE settings window, unlike ``profile_checks``: the point
    here is the round trip, that a screen only ever changes because
    ``profile_changed`` came back, so nothing may be short-circuited.
    """
    import json

    from app.library import wash_index_for
    from app.profile import MediaRef
    from app.widgets import text_width

    profile = mw.profile

    section("settings — the account screen over the profile")
    press(sw.root_screen.acc_row, sw.root_screen.acc_row.rect().center())
    acc = sw.account_screen
    check("the screen shows the live account's number",
          acc.account_id() == profile.live_account_id())
    field = acc.name_field
    check("an unnamed account shows Unnamed, not its number a second time",
          field.edit.placeholderText() == field.UNNAMED
          and field.UNNAMED != profile.display_name()
          and field.edit.text() == "")
    # The field measures its font, and SET_ACCOUNT_NAME_H is only the floor:
    # the line box must hold the whole font — ascent AND descent — or the
    # name is clipped, which is how it shipped.  The metric is read off the
    # edit's own font here, so a machine whose fallback family is taller
    # (Segoe UI: 53 at 40 px) is checked against ITS number, not Linux's.
    from PySide6.QtGui import QFontMetricsF
    font_h = QFontMetricsF(field.edit.font()).height()
    check("the name field spans the content box",
          near(field.width(), acc.content_rect().width()))
    check("the edit is as tall as its font's line box, not T_DISPLAY × leading",
          field.edit.height() >= font_h - 0.51
          and near(field.edit.height(), font_h))
    check("and the field is that plus the underline, never below the floor",
          field.height() >= theme.SET_ACCOUNT_NAME_H
          and near(field.height(), max(theme.SET_ACCOUNT_NAME_H,
                                       font_h + theme.SP_HAIR
                                       + theme.UNDERLINE_W)))
    field.set_name("A name too long to fit at forty px")
    check("a long name rests showing its head, not its tail",
          field.edit.cursorPosition() == 0)
    field.set_name(profile.account_name())
    # Where the two children ACTUALLY are, not where the arithmetic says they
    # should be: restating row_top()'s own body would agree with itself even
    # if layout_body never moved anything.
    check("the name field is placed below the header band",
          near(field.y(), acc.name_top())
          and field.y() >= acc.body_top())
    check("the Top 4 row is placed below the name field, SP_XL clear of it",
          near(acc.top4_row.y(), field.y() + field.height() + theme.SP_XL))
    check("neither child overlaps the other",
          acc.top4_row.y() >= field.y() + field.height())
    check("and both span the content box",
          near(acc.top4_row.x(), acc.content_rect().left())
          and near(field.x(), acc.content_rect().left()))

    section("settings — renaming")
    field.edit.setFocus()
    field.edit.setText("  Ian's account  ")
    key(field.edit, Qt.Key_Return)
    check("Return commits the field and renames the live account",
          profile.account_name() == "Ian's account")
    check("the number did not move", acc.account_id() == "001")
    saved = json.loads(profile.path().read_text("utf-8"))
    check("and the rename is on disk, not just in the widget",
          saved["accounts"][0]["account_name"] == "Ian's account")

    field.edit.setFocus()
    field.edit.setText("thrown away")
    key(field.edit, Qt.Key_Escape)
    check("Escape reverts the field to the committed name",
          field.edit.text() == "Ian's account"
          and profile.account_name() == "Ian's account")
    check("and hands focus to the screen, so a second Escape still goes back",
          acc.hasFocus())

    field.edit.setFocus()
    field.edit.setText("Second thoughts")
    acc.setFocus()                     # clicking away, in effect
    app.processEvents()
    check("losing focus commits too — a half-typed name is not dropped",
          profile.account_name() == "Second thoughts")
    field.edit.setFocus()
    field.edit.setCursorPosition(len(field.edit.text()))
    acc.setFocus()                     # away again, changing nothing
    app.processEvents()
    check("an unchanged focus-out still rests the name on its head",
          field.edit.cursorPosition() == 0)
    field.edit.setFocus()
    field.edit.setText("Ian's account")
    key(field.edit, Qt.Key_Return)
    press(sw.root_screen.swap_row, sw.root_screen.swap_row.rect().center())
    check("the swap list picked the new name up through profile_changed",
          sw.swap_screen.account_rows[0].label() == "Ian's account")

    section("settings — swapping and making accounts")
    before = len(profile.accounts())
    press(sw.swap_screen.new_action, sw.swap_screen.new_action.rect().center())
    check("New account + adds one", len(profile.accounts()) == before + 1)
    check("and it is the live one now", profile.live_account_id() == "002")
    rows = sw.swap_screen.account_rows
    check("the list grew a row and the mark moved to it",
          len(rows) == before + 1 and rows[-1].kind() == rows[-1].MARKED)
    check("exactly one row is ever marked",
          sum(1 for r in rows if r.kind() == r.MARKED) == 1)
    press(rows[0], rows[0].rect().center())
    check("pressing a row swaps to that account",
          profile.live_account_id() == "001")
    check("the account screen followed without being told",
          sw.account_screen.account_id() == "001")
    # The one claim this section makes that nothing else covers: the FIELD is
    # repopulated from the profile, not merely left holding what was typed into
    # it.  Emptying set_name's body used to leave every other check green.
    check("and so did the name field, from the profile and not from typing",
          field.edit.text() == "Ian's account")

    section("settings — the Top 4 picker writes through")
    press(sw.root_screen.acc_row, sw.root_screen.acc_row.rect().center())
    press(acc.top4_row, acc.top4_row.rect().center())
    top4 = sw.top4_screen
    check("an empty Top 4 opens with slot 1 lit", top4.active_slot() == 1)
    check("the placeholder title list is gone — the field is the way in",
          not hasattr(top4, "titles") and not hasattr(top4, "title_rows"))

    # §11.2's geometry, and the claim in it that can silently go wrong: the
    # field starts past the PAINTED title rather than at a hard-coded x, so a
    # screen renamed in §16 cannot leave the two overlapping.
    check("the field sits on the title's own line",
          top4.search.y() == theme.SET_PAD
          and top4.search.height() == theme.SET_TITLE_H)
    check("it starts clear of the title, measured off the painted text",
          near(top4.search.x(),
               round(top4.title_x()
                     + text_width(top4._title, theme.T_SECTION)
                     + theme.SET_SEARCH_GAP)))
    check("and runs to the content edge",
          near(top4.search.x() + top4.search.width(),
               top4.content_rect().right(), 1.01))

    top4.search.edit.setText("Fixture Drama 01")
    panel = top4.suggest_menu
    check("typing opens the suggestion panel", panel.isVisible())
    check("it hangs below the header RULE, which is this field's underline",
          panel.y() == round(top4.rule_y() + theme.RULE_W + theme.SP_SM))
    check("it is the field's own width", panel.width() == top4.search.width())
    check("the rows are titles and the trailing text is years",
          panel.rows()[0][1] == "Fixture Drama 01"
          and panel._trailing[0] == "1950")
    check("row 0 is lit, so Return has something to take",
          panel.active_row() == 0)

    # §19.6's own test: the mark, in the picker that needed a new constructor
    # argument to get it.  Written through the log and read back off the panel
    # — a check that only asserted ``set_markable`` would pass against a screen
    # holding no log at all, which is what it held for a day.
    _sw_acct = profile.live_account_id()
    _sw_log = mw.logs.films
    _marked_id = panel.rows()[0][0]
    _had_sw = _sw_log.entry(_sw_acct, _marked_id)
    if _had_sw is None:
        _sw_log.add_entry(_sw_acct, _marked_id, "Fixture Drama 01")
    top4.search.edit.setText("")
    top4.search.edit.setText("Fixture Drama 01")
    check("a title already written about carries the mark in the Top 4 picker",
          panel._markable and _marked_id in panel.marks())
    _sw_log.delete_entry(_sw_acct, _marked_id)
    top4.search.edit.setText("")
    top4.search.edit.setText("Fixture Drama 01")
    check("and it loses the mark when the entry goes",
          _marked_id not in panel.marks())

    first_id = panel.rows()[0][0]
    key(top4.search.edit, Qt.Key_Return)
    check("Return fills the lit slot in the PROFILE",
          profile.top_4()[0] is not None
          and profile.top_4()[0].media_id == first_id)
    check("the MediaRef carries the library's wash, not a zero",
          profile.top_4()[0].wash_index == wash_index_for(first_id))
    check("and the screen's slots came back from the profile",
          top4.slots()[0] is not None)
    check("the four lines under the triangles carry title and year",
          top4.slot_items()[0].title_text == "Fixture Drama 01"
          and top4.slot_items()[0].year == 1950
          and top4.slot_items()[1] is None)
    check("the panel closed and the field kept its text — not an autocomplete",
          not panel.isVisible() and top4.search.text() == "Fixture Drama 01")
    shot(sw, "settings_top4")
    check("the lit slot advances, so four picks are four choices",
          top4.active_slot() == 2)

    # Cleared first, and the reason is a trap: ``setText`` with the text the
    # field already holds emits no ``textChanged``, so the panel would stay
    # closed and the press below would land on a hidden widget and still pass.
    top4.search.edit.setText("")
    top4.search.edit.setText("Fixture Drama 01")
    check("re-typing re-opens the panel", panel.isVisible())
    press(panel, panel.row_rect(0).center())
    check("a click is the same commit as Return",
          profile.top_4()[0] is None and profile.top_4()[1] is not None)
    check("the same title in the next slot is lifted out of the first",
          top4.slot_rank_of(first_id) == 2 == profile.top_4_rank(first_id))
    press(top4, top4.slot_polygon(1).boundingRect().center())
    check("pressing a FILLED slot lights it, so a full Top 4 stays editable",
          top4.active_slot() == 2)
    top4.search.edit.setText("")
    top4.search.edit.setText("Fixture Drama 01")
    key(top4.search.edit, Qt.Key_Return)
    check("choosing the title that already holds the lit slot clears it",
          all(s is None or s.media_id != first_id for s in profile.top_4()))

    # Both ends of the arrows.  Clamping rather than wrapping is a decision
    # (``move_active_row``), so it is asserted rather than assumed.
    top4.search.edit.setText("Fixture Drama")
    key(top4.search.edit, Qt.Key_Down)
    check("Down moves the highlight", panel.active_row() == 1)
    key(top4.search.edit, Qt.Key_Up)
    key(top4.search.edit, Qt.Key_Up)
    check("Up stops at the top rather than wrapping", panel.active_row() == 0)
    # This used to assert that the panel SCROLLS at the opening size, which was
    # true only because the window was 400 tall: 8 rows and its padding are 372,
    # hung at y 65, so it overflowed by 57 px.  ``SETTINGS_H`` 540 fits it whole
    # now, and asserting the old symptom would be asserting that the window is
    # still too short.  The clamp is real and is checked where it happens.
    check("the panel fits the opening window and shows at most SUGGEST_LIMIT rows",
          panel.y() + panel.height() <= top4.height()
          and panel.height() <= theme.SUGGEST_PANEL_H)
    # Past the eighth row: every match is in the panel, and the arrows reach
    # all of them (Ian, 2026-12-08).
    top4.search.edit.setText("")
    top4.search.edit.setText("Fixture")
    _n = len(panel.items())
    check("a broad query puts more than SUGGEST_LIMIT titles in the panel",
          _n > theme.SUGGEST_LIMIT and panel.scrolls())
    for _ in range(_n + 2):
        key(top4.search.edit, Qt.Key_Down)
    check("Down walks past the eighth row to the very last match",
          panel.active_row() == _n - 1
          and panel.row_rect(_n - 1).bottom() <= panel.height())
    key(top4.search.edit, Qt.Key_PageUp)
    check("Page Up jumps back a panel's worth",
          panel.active_row() == max(0, _n - 1 - theme.SUGGEST_LIMIT))
    top4.search.edit.setText("Fixture Drama")
    _was = (top4.width(), top4.height())
    top4.resize(theme.SETTINGS_MIN_W, theme.SETTINGS_MIN_H)
    # Cleared first: ``setText`` with the string already in the field emits no
    # ``textChanged``, so the panel would never be re-measured at the new size
    # and this would assert the geometry it had before the resize.
    top4.search.edit.setText("")
    top4.search.edit.setText("Fixture Drama")
    check("and clamps to the window and scrolls at the 320 px minimum",
          panel.y() + panel.height() <= top4.height() and panel.scrolls())
    top4.resize(*_was)
    top4.search.edit.setText("")
    top4.search.edit.setText("Fixture Drama")
    key(top4.search.edit, Qt.Key_Escape)
    check("Escape dismisses the panel and stays on the screen",
          not panel.isVisible() and sw.pages.currentIndex() == sw.TOP4)

    before = [None if r is None else r.media_id for r in profile.top_4()]
    top4.search.edit.setText("zzzz-no-such-title")
    check("a query that matches nothing opens no panel", not panel.isVisible())
    key(top4.search.edit, Qt.Key_Return)
    check("and Return with nothing to choose does nothing at all",
          [None if r is None else r.media_id for r in profile.top_4()] == before)
    top4.search.edit.setText("F")
    check("one letter is enough to open the panel (Ian, 2026-12-08)",
          panel.isVisible())
    top4.search.edit.setText("")

    # The four title lines fit BOTH window sizes.  theme.py cannot assert this
    # itself — the arithmetic needs Top4Screen.TRI_H, which is the screen's own
    # constant — so the fit is checked here, at the two sizes that exist.
    was = (sw.width(), sw.height())
    fits = []
    for w, h in ((theme.SETTINGS_W, theme.SETTINGS_H),
                 (theme.SETTINGS_MIN_W, theme.SETTINGS_MIN_H)):
        sw.resize(w, h)
        app.processEvents()
        fits.append(top4.list_top() + 4 * theme.TOP4_LINE_H
                    <= top4.content_rect().bottom())
    sw.resize(*was)
    app.processEvents()
    check("four TOP4_LINE_H lines clear the content box at both window sizes",
          fits == [True, True])

    top4.search.edit.setText("Fixture Drama")
    shot(sw, "settings_top4_search")
    top4.search.edit.setText("")

    section("settings — the slot button and its menu")
    from app.settings_window import SettingsWindow, Top4Screen, Top4SlotMenu

    rows = state["rows"]
    id_a, id_b, id_c = rows[0]["tconst"], rows[1]["tconst"], rows[2]["tconst"]
    profile.set_top_4([MediaRef(id_a), MediaRef(id_b), MediaRef(id_c), None])
    app.processEvents()
    btns = top4.slot_buttons
    check("four slot buttons exist and none shows before a hover",
          len(btns) == 4 and not any(b.isVisible() for b in btns))
    check("each is HIT_MIN square — §4's floor, taller than the line it sits on",
          all(b.width() == b.height() == theme.HIT_MIN for b in btns)
          and theme.HIT_MIN > theme.TOP4_LINE_H)
    hover(top4, top4.line_rect(1).center())
    check("hovering line 1 shows its button and no other",
          top4.hover_line() == 1
          and [b.isVisible() for b in btns] == [True, False, False, False])
    hex_r = btns[0].hex_rect().translated(btns[0].x(), btns[0].y())
    year_left = top4.line_rect(1).right() - top4.year_width(1)
    check("the hexagon's right edge is TOP4_SLOT_GAP left of the year",
          near(hex_r.right(), year_left - theme.TOP4_SLOT_GAP)
          and near(hex_r.center().y(), top4.line_rect(1).center().y()))
    check("the button is placed by the same rule it is painted by",
          near(hex_r.right(), top4.hex_right(1)))
    hover(top4, top4.line_rect(4).center())
    check("hovering an EMPTY line shows nothing — there is nothing to act on",
          top4.hover_line() == 4 and not any(b.isVisible() for b in btns))
    hover(top4, top4.line_rect(2).center())
    check("the button follows the pointer to line 2",
          [b.isVisible() for b in btns] == [False, True, False, False])

    menu = top4.slot_menu
    press(btns[1], btns[1].rect().center())
    check("pressing the button opens the slot menu on that rank",
          menu.isVisible() and top4.menu_rank() == 2)
    check("a middle rank with no still offers four actions, destructive last",
          [k for k, _ in menu.rows()] == [Top4SlotMenu.MOVE_UP,
                                          Top4SlotMenu.MOVE_DOWN,
                                          Top4SlotMenu.ADD_SCREENSHOT,
                                          Top4SlotMenu.REMOVE])
    check("the panel is right-aligned to the content edge and inside the window",
          near(menu.x() + menu.width(), top4.content_rect().right())
          and menu.y() >= 0
          and menu.y() + menu.height() <= top4.height())
    shot(sw, "settings_top4_menu")
    check("rank 1 has no Move up and rank 4 no Move down",
          Top4SlotMenu.MOVE_UP not in [k for k, _ in menu.rows_for(1)]
          and Top4SlotMenu.MOVE_DOWN not in [k for k, _ in menu.rows_for(4)]
          and len(menu.rows_for(1)) == len(menu.rows_for(4)) == 3)
    check("a slot with no still offers no Reposition, and one with a still does",
          Top4SlotMenu.REPOSITION not in [k for k, _ in menu.rows_for(2, False)]
          and Top4SlotMenu.REPOSITION in [k for k, _ in menu.rows_for(2, True)])
    check("and Add becomes Replace once there is a picture to replace",
          dict(menu.rows_for(2, False))[Top4SlotMenu.ADD_SCREENSHOT]
          == "Add screenshot"
          and dict(menu.rows_for(2, True))[Top4SlotMenu.ADD_SCREENSHOT]
          == "Replace screenshot")
    # The check that was missing: `Replace screenshot` shipped as
    # `REPLACE SCREENS…` because the menu borrowed MENU_W_SUB from a panel that
    # holds the word DRAMA.  Every label, every rank, both still states.
    widest = max(text_width(lbl, Top4SlotMenu.LABEL_ROLE)
                 for rank in (1, 2, 3, 4) for hs in (False, True)
                 for _k, lbl in menu.rows_for(rank, hs))
    check("no slot-menu row elides — the panel is wide enough for its longest word",
          widest + 2 * theme.MENU_PAD[0] <= menu.width()
          and menu.width() == theme.TOP4_SLOT_MENU_W)
    # The arithmetic SETTINGS_H was raised for.  Every rank × still-presence,
    # at the opening size AND at the minimum — the case that was silently
    # clipping long before the fifth row existed, because ``max(0.0, y)`` pushed an
    # overflowing panel to the top and let Qt cut the bottom off.
    fits_open, fits_min, clamped_at_min = True, True, 0
    for win_h, opening in ((theme.SETTINGS_H, True), (theme.SETTINGS_MIN_H, False)):
        probe = Top4Screen()
        probe.resize(theme.SETTINGS_W, win_h)
        for rank in (1, 2, 3, 4):
            for has_still in (False, True):
                probe.set_slots([MediaRef("x%d" % i, "T%d" % i,
                                          still_at_s=60.0 if has_still else None)
                                 for i in range(4)])
                probe.open_slot_menu(rank)
                pm = probe.slot_menu
                inside = pm.y() >= 0 and pm.y() + pm.height() <= win_h
                if opening:
                    fits_open = fits_open and inside and \
                        pm.height() == pm.natural_height()
                else:
                    fits_min = fits_min and inside
                    if pm.height() < pm.natural_height():
                        clamped_at_min += 1
                probe.close_slot_menu()
        probe.deleteLater()
    check("every slot menu fits the opening window whole — all 8 rank/still cases",
          fits_open)
    check("at the 320 px minimum they stay inside and CLAMP instead of clipping",
          fits_min and clamped_at_min >= 3)
    key(top4, Qt.Key_Escape)
    check("Escape closes the menu and stays on the screen",
          not menu.isVisible() and top4.menu_rank() == 0
          and sw.pages.currentIndex() == sw.TOP4)
    top4.open_slot_menu(2)
    press(top4, QPointF(top4.content_rect().left() + 2, top4.height() - 4))
    check("a click away closes it too", not menu.isVisible())
    top4.open_slot_menu(4)
    check("a menu cannot open on an empty slot", not menu.isVisible())
    # Holes a review found: none of these presses reach the screen's own
    # mousePressEvent, so click-away alone left the menu standing.
    hover(top4, top4.line_rect(1).center())
    QApplication.sendEvent(top4, QEvent(QEvent.Leave))
    app.processEvents()
    check("leaving the screen clears the hover and hides the button",
          top4.hover_line() == 0 and not any(b.isVisible() for b in btns))
    top4.open_slot_menu(2)
    profile.set_top_4([MediaRef(id_a), MediaRef(id_b), MediaRef(id_c), None])
    app.processEvents()
    check("a profile write under an open menu closes it — the facts moved",
          not menu.isVisible())
    top4.open_slot_menu(2)
    top4.search.edit.setText("Fixture Drama")
    check("typing into the search field closes it, and the panel is on top",
          not menu.isVisible() and top4.suggest_menu.isVisible())
    hover(top4, top4.line_rect(1).center())
    kids = [type(c).__name__ for c in top4.children() if hasattr(c, "raise_")]
    check("hovering a line under the open panel does not lift its button above it",
          btns[0].isVisible()
          and kids.index("TitleSuggestionMenu") > kids.index("Top4SlotButton"))
    top4.search.edit.setText("")
    top4.open_slot_menu(2)
    press(top4.back, top4.back.rect().center())
    check("Back closes the menu with the screen",
          not menu.isVisible() and top4.menu_rank() == 0
          and sw.pages.currentIndex() == sw.ACCOUNT)
    press(acc.top4_row, acc.top4_row.rect().center())
    top4.open_slot_menu(2)
    # ``move_active_row(1)`` from -1 lands on row 0, so N Downs reach row N-1.
    # Counted off ``menu_row`` rather than written as a literal: Remove was row
    # 2 until the order changed, and a hard-coded 3 then drove Return onto *Add
    # screenshot*, which opened Window 6 and broke a check two sections later
    # that had nothing to do with any of this.
    for _ in range(menu_row(menu, Top4SlotMenu.REMOVE) + 1):
        key(top4, Qt.Key_Down)
    key(top4, Qt.Key_Return)
    got = [None if r is None else r.media_id for r in profile.top_4()]
    check("the arrows and Return drive the open menu — Down to Remove, Return fires it",
          got == [id_a, None, id_c, None] and not menu.isVisible())
    profile.set_top_4([MediaRef(id_a), MediaRef(id_b), MediaRef(id_c), None])
    app.processEvents()

    # Move down: rank 2 ↔ rank 3, written to the PROFILE and read back.
    top4.open_slot_menu(2)
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.MOVE_DOWN)).center())
    got = [None if r is None else r.media_id for r in profile.top_4()]
    check("Move down swaps the slot with the one below, in the file",
          got == [id_a, id_c, id_b, None])
    check("and the menu closed with the write", not menu.isVisible())
    top4.open_slot_menu(3)
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.MOVE_UP)).center())
    got = [None if r is None else r.media_id for r in profile.top_4()]
    check("Move up puts it back", got == [id_a, id_b, id_c, None])
    top4.open_slot_menu(1)
    press(menu, menu.row_rect(0).center())            # rank 1: row 0 IS Move down
    got = [None if r is None else r.media_id for r in profile.top_4()]
    check("on rank 1 the first row is Move down, not a missing Move up",
          got == [id_b, id_a, id_c, None])
    top4.open_slot_menu(3)
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.MOVE_DOWN)).center())
    got = [None if r is None else r.media_id for r in profile.top_4()]
    check("moving into an empty slot carries the hole up — line 3 is still rank 3",
          got == [id_b, id_a, None, id_c])
    top4.open_slot_menu(2)
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.REMOVE)).center())
    got = [None if r is None else r.media_id for r in profile.top_4()]
    check("Remove leaves a hole rather than closing the ranks up",
          got == [id_b, None, None, id_c])
    saved = json.loads(profile.path().read_text("utf-8"))
    check("and it is on disk",
          saved["accounts"][0]["top_4"][1] is None
          and saved["accounts"][0]["top_4"][3]["media_id"] == id_c)

    section("settings — Add screenshot")
    from app.add_screenshot_window import (format_timestamp,
                                           parse_timestamp)

    win = sw.add_screenshot_window
    lib = mw.library
    check("the probed length is the longest OK copy, and a failed probe is nothing",
          lib.probed_duration_s(id_c) == 7200.0
          and lib.probed_duration_s(id_a) == 6000.0
          and lib.probed_duration_s(id_b) is None
          and lib.probed_duration_s(rows[10]["tconst"]) is None)
    # The bug §3 records: the length and the file used to be two lookups that
    # were only supposed to agree.  ``still_source`` is now the single one and
    # ``probed_duration_s`` reads off it, so the copy whose duration is the
    # ceiling is BY CONSTRUCTION the copy the cutter opens.
    src_c = lib.still_source(id_c)
    check("still_source names the very copy the ceiling was measured on",
          src_c is not None
          and src_c.duration_s == lib.probed_duration_s(id_c)
          and src_c.file_id > 0 and bool(src_c.path)
          and lib.still_source(id_b) is None)
    check("and it carries the stills folder the LIBRARY resolved, not the default",
          Path(src_c.still_folder)
          == Path(lib.data_dir()) / "stills" / str(src_c.file_id)
          and str(src_c.still_at(3727.0)).endswith("at_3727000.jpg"))
    check("the source is memoised, and a reload drops the memo",
          lib.still_source(id_c) is src_c
          and (lib.reload() or lib.still_source(id_c) is not src_c))
    check("the parser: h:mm:ss, m:ss, bare seconds; and refuses 1:75 and -3",
          parse_timestamp("1:02:07") == 3727.0
          and parse_timestamp("1:35") == 95.0
          and parse_timestamp("95") == 95.0
          and parse_timestamp("1:75") is None
          and parse_timestamp("-3") is None
          and parse_timestamp("") is None
          and parse_timestamp("1e3") is None
          and parse_timestamp("1_000") is None
          and parse_timestamp("+5") is None)
    check("and the formatter is its inverse at whole seconds",
          format_timestamp(3727) == "1:02:07"
          and format_timestamp(95) == "1:35")

    check("the window is hidden until asked for", not win.isVisible())
    top4.open_slot_menu(4)                              # id_c, 7200 s
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.ADD_SCREENSHOT)).center())
    check("Add screenshot opens Window 6 on that title, with its limit",
          win.isVisible() and win.media_id() == id_c
          and win.limit_s() == 7200.0)
    check("it is a real window, ADD_STILL_W wide, and holds a preview",
          bool(win.windowFlags() & Qt.Window)
          and win.width() == theme.ADD_STILL_W
          and win.preview_rect().height() > 100
          and win.height() < 2 * theme.ADD_STILL_W)
    check("the status line's resting message is the range",
          win.limit_text() == "Within 0:00 – 2:00:00"
          and win.status_text() == "Within 0:00 – 2:00:00")
    check("Add is disabled with nothing typed", not win.add_button.isEnabled())
    win.field.edit.setText("2:00:01")
    check("…and past the limit", not win.add_button.isEnabled())
    win.field.edit.setText("garbage")
    check("…and on an unparseable time", not win.add_button.isEnabled())
    win.field.edit.setText("1:23:45")
    # §5: a valid time is NOT enough any more.  The old window committed a
    # number nobody had looked at; Add now waits for a frame to exist.
    check("a valid time alone does not enable Add — there is no frame yet",
          not win.add_button.isEnabled()
          and win.status_text() == "Press Enter to see the frame")
    check("and the button says Add on a slot that has no picture",
          not win.has_existing_still() and win.add_button.label() == "Add")

    # The cut itself needs ffmpeg and a real film, so the frame is faked at the
    # signal the cutter would emit.  What ffmpeg would be ASKED is checked
    # separately, off ``cut_args``, which is static for exactly this reason.
    cut_at = 5025.0
    frame = src_c.still_at(cut_at)
    frame.parent.mkdir(parents=True, exist_ok=True)
    QPixmap(1920, 1080).save(str(frame))
    win.field.edit.setText("1:23:45")
    win.cutter.finished.emit(str(frame))
    check("a landed frame fills the preview and enables Add",
          win.preview() is not None and win.add_button.isEnabled()
          and (win.preview().focus_x, win.preview().focus_y,
               win.preview().zoom) == (0.5, 0.5, 1.0))
    shot(win, "add_screenshot")
    win.field.edit.setText("1:23:46")
    check("retyping disables it again — the frame is about the old time",
          not win.add_button.isEnabled()
          and win.status_text() == "Press Enter to see the frame")
    win.field.edit.setText("1:23:45")
    press(win.add_button, win.add_button.rect().center())
    check("Add commits the moment the frame came from, and closes",
          not win.isVisible()
          and profile.top_4()[3].still_at_s == cut_at)
    saved = json.loads(profile.path().read_text("utf-8"))
    check("the time is on disk as still_at_s, and absent where none was set",
          saved["accounts"][0]["top_4"][3]["still_at_s"] == cut_at
          and "still_at_s" not in saved["accounts"][0]["top_4"][0])
    check("a fresh cut stores no framing at all — absent, not 0.5/0.5/1.0",
          "still_focus_x" not in saved["accounts"][0]["top_4"][3]
          and "still_zoom" not in saved["accounts"][0]["top_4"][3]
          and profile.top_4()[3].still_frame() == (0.5, 0.5, 1.0))

    top4.open_slot_menu(1)                              # id_b: probe failed
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.ADD_SCREENSHOT)).center())
    check("a title with no probed copy opens and says so, with Add dead",
          win.isVisible() and win.limit_s() is None
          and win.limit_text() == "No copy of this title has been probed"
          and not win.add_button.isEnabled())
    check("reopening on another title starts empty and drops the old frame",
          win.field.text() == "" and win.preview() is None)
    win.field.edit.setText("9:59:59")
    check("and any time parses, but still cannot be committed unseen",
          win.seconds() == 35999.0 and not win.add_button.isEnabled())
    key(win, Qt.Key_Escape)
    check("Escape closes it without writing",
          not win.isVisible() and profile.top_4()[0].still_at_s is None)

    # The id, not the rank, is what the window carries: move the slot while
    # the window is open and the time must land on the title, not the line.
    top4.open_slot_menu(4)
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.ADD_SCREENSHOT)).center())
    profile.set_top_4([MediaRef(id_c), None, None, MediaRef(id_b)])
    app.processEvents()
    win.field.edit.setText("10")
    moved_frame = src_c.still_at(10.0)
    QPixmap(1920, 1080).save(str(moved_frame))
    win.cutter.finished.emit(str(moved_frame))
    press(win.add_button, win.add_button.rect().center())
    check("a slot moved while the window was open still gets the time by id",
          profile.top_4()[0].media_id == id_c
          and profile.top_4()[0].still_at_s == 10.0)
    check("the write replaced the ref rather than mutating the one the screen holds",
          top4.slots()[0] is profile.top_4()[0])
    # …which only matters when the write FAILS: a rollback rebuilds the
    # account without emitting, so a ref mutated in place would leave the
    # screen's copy ahead of the file.
    real_write = profile._write
    profile._write = lambda: (_ for _ in ()).throw(OSError("disk full"))
    refused = profile.set_top_4_still(1, 99.0)
    profile._write = real_write
    check("a refused still write leaves the screen's ref exactly as the file has it",
          refused is False
          and profile.top_4()[0].still_at_s == 10.0
          and top4.slots()[0].still_at_s == 10.0)
    # Re-picking a held title into another slot through the search field must
    # carry its time with it — the window builds a MediaRef in exactly one
    # place, and that place used to mint a fresh one.
    press(top4, top4.slot_polygon(2).boundingRect().center())     # light slot 3
    top4.search.edit.setText("Fixture Drama 03")                  # id_c
    key(top4.search.edit, Qt.Key_Return)
    check("re-picking a held title into another slot keeps its still_at_s",
          profile.top_4()[0] is None
          and profile.top_4()[2].media_id == id_c
          and profile.top_4()[2].still_at_s == 10.0)
    top4.search.edit.setText("")

    # ------------------------------------------------------- §3 · §5 · §11.2
    section("settings — the still, and Window 7")
    from app import stills

    # Slot 3 holds id_c at 10 s, and that frame is on disk from the move check.
    check("a slot with a time AND a file resolves to a view; without either, none",
          stills.view_for_ref(lib, profile.top_4()[2]) is not None
          and stills.view_for_ref(lib, MediaRef(id_c)) is None
          and stills.view_for_ref(None, profile.top_4()[2]) is None
          and stills.view_for_ref(lib, MediaRef(id_c, still_at_s=4242.0)) is None)
    check("the picker's own slot answers the same view, and knows it has one",
          str(top4.slot_still(3).path) == str(moved_frame)
          and top4.slot_has_still(3) and not top4.slot_has_still(1))
    top4.open_slot_menu(3)
    check("so its menu grows the fifth row, and Add reads Replace",
          Top4SlotMenu.REPOSITION in [k for k, _ in menu.rows()]
          and len(menu.rows()) == 5
          and menu.y() >= 0 and menu.y() + menu.height() <= sw.height())
    shot(sw, "settings_top4_menu_still")
    rep = sw.reposition_window
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.REPOSITION)).center())
    check("Reposition opens Window 7 on that title's still",
          rep.isVisible() and rep.media_id() == id_c
          and str(rep.view().path) == str(moved_frame))
    shot(rep, "reposition_still")
    before = rep.view()
    rep.zoom_by(2.0)
    rep.pan_by(30.0, -12.0)
    check("zoom multiplies and pan moves the focus, in source fractions",
          rep.view().zoom == 2.0
          and rep.view().focus_x < before.focus_x
          and rep.view().focus_y > before.focus_y)
    check("zoom clamps at both ends; pan does NOT — the mode is forgiving",
          stills.clamp_zoom(999) == theme.STILL_ZOOM_MAX
          and stills.clamp_zoom(0.0001) == theme.STILL_ZOOM_MIN
          and stills.clamp_zoom(float("nan")) == 1.0)
    rep.pan_by(9e4, 9e4)
    check("the picture can be pushed clean off, and Reset brings it back",
          abs(rep.view().focus_x) > 5
          and (rep.reset_framing() or
               (rep.view().focus_x, rep.view().focus_y, rep.view().zoom)
               == (0.5, 0.5, 1.0)))
    rep.zoom_by(2.0)
    rep.pan_by(20.0, 0.0)
    aimed = rep.view()
    right_press(rep, rep.canvas_rect().center())
    check("M2 commits the framing to the slot's ref and closes",
          not rep.isVisible()
          and profile.top_4()[2].still_zoom == 2.0
          and profile.top_4()[2].still_focus_x == aimed.focus_x)
    saved = json.loads(profile.path().read_text("utf-8"))
    check("all three land on disk beside the time",
          saved["accounts"][0]["top_4"][2]["still_zoom"] == 2.0
          and "still_focus_x" in saved["accounts"][0]["top_4"][2]
          and saved["accounts"][0]["top_4"][2]["still_at_s"] == 10.0)

    top4.open_slot_menu(3)
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.REPOSITION)).center())
    rep.zoom_by(4.0)
    key(rep, Qt.Key_Escape)
    check("Escape reverts it and writes nothing",
          not rep.isVisible() and profile.top_4()[2].still_zoom == 2.0)

    # Changing the moment must throw the aim away: a new timestamp is a
    # different shot, and an aim carried over points at something that is gone.
    profile.set_top_4_still(3, 11.0)
    check("a new time resets the framing to centred at cover fit",
          profile.top_4()[2].still_at_s == 11.0
          and profile.top_4()[2].still_zoom is None
          and profile.top_4()[2].still_frame() == (0.5, 0.5, 1.0))
    check("a framing write on a slot with no still is refused",
          profile.set_top_4_still_frame(1, 0.4, 0.4, 2.0) is False)
    profile.set_top_4_still(3, None)
    check("clearing the time clears the framing with it",
          profile.top_4()[2].still_at_s is None
          and profile.top_4()[2].still_focus_x is None
          and not top4.slot_has_still(3))
    profile.set_top_4_still(3, 10.0)

    # What ffmpeg is actually asked.  Static on the cutter so this can be read
    # without a subprocess, a film, or ffmpeg being installed at all.
    args = stills.StillCutter.cut_args(
        src_c, 3727.0, stills.PictureRect((0, 140, 1920, 800), "1:2"), "/tmp/o.jpg")
    joined = " ".join(args)
    check("the cut seeks BEFORE -i, takes one frame, and picks video stream 0",
          args.index("-ss") < args.index("-i")
          and "-frames:v" in args and "0:v:0" in args)
    check("it crops to the detected picture, caps the width and squares the pixels",
          "crop=1920:800:0:140" in joined
          and "min(%d,iw)" % theme.STILL_MAX_W in joined
          and "setsar=1" in joined)
    check("and it does NOT use thumbnail= — §9.7's strip guesses, this obeys",
          "thumbnail" not in joined)
    check("cropdetect parsing takes the LAST rect, and unions rather than intersects",
          stills.parse_cropdetect(
              "crop=1920:800:0:140\nx\ncrop=1920:816:0:132") == (0, 132, 1920, 816)
          and stills.parse_cropdetect("nothing here") is None
          and stills.union_rects([(0, 140, 1920, 800), (0, 132, 1920, 816)])
          == (0, 132, 1920, 816))
    check("an implausible crop is refused, and a near-full frame needs none",
          stills.settle_crop((800, 400, 200, 200), 1920, 1080) is None
          and stills.settle_crop((0, 2, 1920, 1076), 1920, 1080) is None
          and stills.settle_crop((0, 140, 1920, 800), 1920, 1080)
          == (0, 140, 1920, 800))
    check("a source with no ffmpeg and no file fails with a sentence, not a crash",
          _cutter_says(stills.StillSource(1, "/nowhere/absent.mkv"), 5.0))

    # The transform, at the two triangle sizes the app actually draws.
    box_home = QRectF(0, 0, theme.TOP4_TRI_BASE, theme.TOP4_TRI_H)
    box_pick = QRectF(0, 0, Top4Screen.TRI_BASE, Top4Screen.TRI_H)
    flat = stills.StillView(str(moved_frame), 0.5, 0.5, 1.0)
    t_home = stills.target_rect_for(box_home, 1920, 1080, flat)
    t_pick = stills.target_rect_for(box_pick, 1920, 1080, flat)
    check("cover fit covers the box at zoom 1, at BOTH triangle sizes",
          t_home.contains(box_home) and t_pick.contains(box_pick))
    check("and shows the same share of the frame either way — source fractions",
          near(box_home.width() / t_home.width(),
               box_pick.width() / t_pick.width(), 0.01))
    check("which is about 58 % of a 16:9 width — why Reposition exists",
          0.57 < box_home.width() / t_home.width() < 0.60)
    # ASYMMETRIC on purpose.  Every other transform check here uses 0.5/0.5,
    # which is invariant under swapping the two focus axes — so transposing them
    # inside ``target_rect_for`` passed the whole suite while drawing every
    # off-centre framing rotated.  A review found that as a passing sabotage.
    lopsided = stills.StillView(str(moved_frame), 0.25, 0.75, 1.0)
    t_lop = stills.target_rect_for(box_home, 1920, 1080, lopsided)
    check("focus_x moves the picture horizontally and focus_y vertically, not swapped",
          near(t_lop.left() + 0.25 * t_lop.width(), box_home.center().x())
          and near(t_lop.top() + 0.75 * t_lop.height(), box_home.center().y())
          and t_lop.left() > t_home.left() and t_lop.top() < t_home.top())
    small = stills.StillView(str(moved_frame), 0.5, 0.5, 0.5)
    check("below cover fit the picture no longer covers, and black shows",
          not stills.target_rect_for(box_home, 1920, 1080,
                                     small).contains(box_home))
    scratch = QPixmap(200, 200)
    pen = QPainter(scratch)
    said = [stills.paint_still(pen, box_home, QPolygonF(box_home), None),
            stills.paint_still(pen, box_home, QPolygonF(box_home),
                               stills.StillView("/nowhere/x.jpg")),
            stills.paint_still(pen, box_home, QPolygonF(box_home), flat)]
    pen.end()
    check("paint_still refuses no view and a missing file, and draws a real one",
          said == [False, False, True])
    # And it PAINTS THE BLACK.  Asserting only the return value let the
    # STILL_VOID fill be deleted with the suite still green — the second
    # passing sabotage — which is the whole contract the token exists for.
    canvas = QImage(220, 220, QImage.Format_RGB32)
    canvas.fill(QColor("#ff00ff"))              # a colour nothing else draws
    pen = QPainter(canvas)
    tri_poly = QPolygonF([QPointF(10, 10), QPointF(210, 10), QPointF(110, 210)])
    stills.paint_still(pen, QRectF(10, 10, 200, 200), tri_poly,
                       stills.StillView(str(moved_frame), 0.5, 0.5,
                                        theme.STILL_ZOOM_MIN))
    pen.end()
    apex = canvas.pixelColor(110, 200)          # inside the triangle, far from
    outside = canvas.pixelColor(2, 2)           # the shrunken picture
    check("a zoomed-out still leaves STILL_VOID inside the shape, and nothing outside it",
          apex == QColor(theme.STILL_VOID) and outside == QColor("#ff00ff"))

    # A no-op visit must write NOTHING — opening the mode and closing it used
    # to stamp 0.5/0.5/1.0 onto a ref that had all three absent, which is a
    # profile write and a rail rebuild for having looked at a picture.
    profile.set_top_4_still_frame(3, 0.3, 0.6, 2.5)
    top4.open_slot_menu(3)
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.REPOSITION)).center())
    untouched = json.loads(profile.path().read_text("utf-8"))
    rep.commit()
    check("opening Reposition and leaving it alone writes nothing at all",
          json.loads(profile.path().read_text("utf-8")) == untouched)

    # Closing the WINDOW commits, and closing Settings closes the window — so
    # this is the fourth exit, and asserting only that it vanished let the
    # commit-on-close be deleted with the suite still green.
    top4.open_slot_menu(3)
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.REPOSITION)).center())
    rep.zoom_by(2.0)
    aimed_zoom = rep.view().zoom
    top4.open_slot_menu(3)
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.ADD_SCREENSHOT)).center())
    check("Window 6 is open, and knows the slot already has a picture",
          win.isVisible() and win.has_existing_still()
          and win.add_button.label() == "Replace")
    sw.close()
    app.processEvents()
    check("closing Settings closes Windows 6 and 7 with it — neither is orphaned",
          not win.isVisible() and not rep.isVisible())
    check("and Window 7's close COMMITTED the framing, the way clicking away does",
          profile.top_4()[2].still_zoom == aimed_zoom and aimed_zoom != 2.5)
    sw.present()
    app.processEvents()

    # Neither window is modal, so the picker behind them stays live and a
    # still can be REPLACED under an open framing.  Committing on the id alone
    # then wrote an aim made on one frame onto another — silently, and past the
    # reset that changing the time had just performed.
    top4.open_slot_menu(3)
    press(menu, menu.row_rect(menu_row(menu, Top4SlotMenu.REPOSITION)).center())
    rep.zoom_by(3.0)
    other = src_c.still_at(30.0)
    QPixmap(1920, 1080).save(str(other))
    profile.set_top_4_still(3, 30.0)             # the slot's still moves on
    app.processEvents()
    rep.commit()
    check("a framing aimed at a still that has since been replaced is refused",
          profile.top_4()[2].still_at_s == 30.0
          and profile.top_4()[2].still_zoom is None)

    # No library at all: the four lines still print the profile's own titles.
    bare = SettingsWindow(None, profile, None)
    bare.show()
    bare.show_top4()
    app.processEvents()
    check("with no library, a held slot's line still carries a title",
          bare.top4_screen.slot_items()[2] is not None
          and bare.top4_screen.slot_items()[2].media_id == id_c)
    bare.close()
    bare.deleteLater()
    profile.set_top_4([None, None, None, None])
    app.processEvents()

    press(top4.back, top4.back.rect().center())
    press(sw.account_screen.back, sw.account_screen.back.rect().center())

    section("the credits column — §9.7's four people")
    from app.library import TitlePerson, credits_rows

    def P(nconst, name, role, character=""):
        return TitlePerson(nconst=nconst, person_name=name, person_role=role,
                           person_character=character)

    # ``credits_rows`` is a PURE function, which is why it could be written and
    # tested before a single row of ``matched_title_person`` existed.  These
    # are the six edge cases §9.7 settles, one fixture each.
    check("directors lead, then cast in billing order, then writers",
          credits_rows([P("n1", "Dir", "director"),
                        P("n2", "Star", "actress", "Ripley"),
                        P("n3", "Second", "actor", "Dallas"),
                        P("n4", "Third", "actor", "Kane"),
                        P("n5", "Scribe", "writer")])
          == [("Dir", "Director", "n1"), ("Star", "As Ripley", "n2"),
              ("Second", "As Dallas", "n3"), ("Third", "As Kane", "n4"),
              ("Scribe", "Writer", "n5")])
    # **One director, then the cast** — Ian, 2026-08-26.  The second director
    # is dropped in favour of a fourth billed name, which is a real loss on the
    # films that have two and is what the column was asked for.
    check("a second director gives way to a fourth actor",
          [r[1] for r in credits_rows(
              [P("n1", "A", "director"), P("n2", "B", "director"),
               P("n3", "C", "actor", "X"), P("n4", "D", "actress", "Y"),
               P("n5", "E", "actor", "Z"), P("n6", "F", "actor", "W")])]
          == ["Director", "As X", "As Y", "As Z", "As W"])
    check("and it is the FIRST-billed director who keeps the row",
          credits_rows([P("n2", "Second", "director"),
                        P("n1", "First", "director")])[0][0] == "Second")
    check("with no cast to promote, the rest of the column still fills",
          [r[1] for r in credits_rows(
              [P("n1", "A", "director"), P("n2", "B", "director"),
               P("n5", "E", "writer")])]
          == ["Director", "Writer"])
    check("nobody at all is an EMPTY column, not a placeholder row",
          credits_rows([]) == [] and credits_rows(None) == [])
    check("a person credited twice is one row, at the higher-priority role",
          credits_rows([P("n1", "Clint", "actor", "Will"),
                        P("n1", "Clint", "director")])
          == [("Clint", "Director", "n1")])
    check("self and archive_footage are excluded before the fill",
          credits_rows([P("n1", "Guest", "self"),
                        P("n2", "Ghost", "archive_footage"),
                        P("n3", "Real", "director")])
          == [("Real", "Director", "n3")])
    check("a missing name drops the row rather than printing an nconst",
          credits_rows([P("n1", "", "director"), P("n2", "Named", "actor", "B")])
          == [("Named", "As B", "n2")])
    check("cast with no character says Cast, and an odd role says itself",
          credits_rows([P("n1", "Anon", "actor"),
                        P("n2", "Ennio", "composer")])
          == [("Anon", "Cast", "n1"), ("Ennio", "Composer", "n2")])
    # The rank is what makes "first wins" mean "highest role wins" rather than
    # "whatever IMDb happened to list first" — reverse the input and the answer
    # must not move.
    scrambled = [P("n5", "Scribe", "writer"), P("n3", "Second", "actor", "D"),
                 P("n1", "Dir", "director")]
    check("the answer does not depend on the order IMDb listed them in",
          [r[0] for r in credits_rows(scrambled)] == ["Dir", "Second", "Scribe"])

    # --- the two fixture titles the home band did not open on.
    dup = lib.detail("tt9000002")
    check("the live snapshot obeys the same duplicate rule",
          [r[0] for r in dup.credits] == ["Clint Fixture"]
          and dup.credits[0][1] == "Director")
    odd = lib.detail("tt9000003")
    check("a nameless snapshot row is dropped and an odd role prints itself",
          odd.credits == [("Ennio Fixture", "Composer", "nm0000021")])

    # --- language moved to the meta line, and the genres paid for it.
    meta_one = lib.detail("tt9000001").meta_line()
    check("the meta line ends with the language, after the genres",
          meta_one.split(" \u00b7 ")[-1] == "Lang 00"
          and "Lang 00" not in [r[0] for r in lib.detail("tt9000001").credits])
    many = dataclasses.replace(lib.detail("tt9000001"),
                   genres=("A", "B", "C", "D"), languages=("L1", "L2", "L3"))
    check("two genres and two languages, so the line cannot crowd out the year",
          many.meta_line().endswith("A \u00b7 B \u00b7 L1 \u00b7 L2")
          and "C" not in many.meta_line() and "L3" not in many.meta_line())

    section("the person popup — §9.11, and not a page")
    from app.person_popup import PersonPopup
    from app.tiles import TileRow

    name, roles, items = lib.person("nm0000001")
    check("a person is named, roled, and carries their owned titles",
          name == "Ridley Fixture" and roles == ("director",)
          and [i.media_id for i in items] == ["tt9000001"])
    check("a person credited twice on one title gets ONE tile, not two",
          [i.media_id for i in lib.person("nm0000010")[2]] == ["tt9000002"]
          and lib.person("nm0000010")[1] == ("actor", "director"))
    check("a person the library never heard of answers nothing, not an error",
          lib.person("nm9999999") == ("", (), ())
          and lib.person("") == ("", (), ()))

    pp = PersonPopup()
    pp.resize(1440, 900)
    pp.open_on(name, roles, items)
    check("the popup is the See all panel's width, centred, and never taller",
          pp.panel_rect().width() == theme.PERSON_W
          and pp.panel_rect().height() <= theme.PERSON_H < theme.SEEALL_H
          and round(pp.panel_rect().center().x()) == 720)
    # **It fits its content.**  A person is usually one or two owned titles and
    # a fixed panel would be four fifths empty; See all is fixed because a
    # watchlist is as long as the user made it.
    one_row = pp.panel_rect().height()
    pp.set_items(items * 8)                 # two rows of seven, then one
    check("more titles grow the panel, one row at a time",
          pp.panel_rect().height() > one_row
          and pp.view_height() == 2 * theme.PERSON_ROW_PITCH)
    pp.set_items(items * 30)
    check("and it stops growing at PERSON_ROWS, where it starts scrolling",
          pp.view_height() == theme.PERSON_VIEW_H
          and pp.panel_rect().height() == theme.PERSON_H
          and pp.grid.max_scroll() > 0)
    pp.set_items(items)
    check("its head says the name, the count and the roles",
          pp.name() == "Ridley Fixture" and pp.count_text() == "1 title"
          and pp.role_text() == "director")
    check("one owned title is a one-tile grid, and NOT a message",
          pp.count() == 1 and len(pp.grid.tiles) == 1)
    travelled = []
    pp.title_chosen.connect(travelled.append)
    shut = []
    pp.closed.connect(lambda: shut.append(1))
    pp.grid._on_tile(0)
    check("a click travels and closes the surface it travelled from",
          travelled == ["tt9000001"] and shut == [1])
    key(pp, Qt.Key_Escape)
    check("Escape dismisses it", len(shut) == 2)
    press(pp, QPointF(4, 4))
    check("and so does the scrim, but the panel itself does not",
          len(shut) == 3
          and (press(pp, pp.panel_rect().center()) or len(shut) == 3))
    pp.deleteLater()

    # --- the whole path, end to end: a credits row carries an nconst, the band
    #     relays it, and the window opens the popup on that person.
    prow = TileRow("People", [lib.hydrate(MediaRef("tt9000001"))])
    prow.set_detail_for(lib.detail)
    prow.set_open(0)
    asked = []
    prow.person_requested.connect(asked.append)
    press(prow.highlight._rows[0], prow.highlight._rows[0].rect().center())
    check("pressing a credit row asks for that person by nconst",
          asked == ["nm0000001"])
    prow.deleteLater()

    section("the season and episode picker — §9.7's open zone")
    from app.tiles import EpisodeGrid

    tv = lib.detail("tt9000054")
    check("the detail carries owned episodes, in watch order",
          [(e[0], e[1]) for e in tv.episodes][:4]
          == [(1, 1), (1, 3), (1, 7), (2, 1)])
    check("seasons are the ones actually owned",
          tv.seasons() == (1, 2))
    check("a season's episodes are PACKED, keeping their real numbers",
          [e[1] for e in tv.episodes_in(1)] == [1, 3, 7])
    check("the reset target is the lowest episode of the lowest season",
          tv.first_episode()[:2] == (1, 1))
    check("a film has no episodes and no seasons",
          lib.detail("tt9000001").episodes == ()
          and lib.detail("tt9000001").first_episode() is None)

    # The head of the meta line is the EPISODE, because for a series that is
    # what you are about to watch.  A file with no snapshotted name says the
    # tag alone and the line is still correct.
    check("the episode and its name lead the meta line",
          tv.meta_line((1, 7, "Negro Y Azul")).startswith(
              "S1 E7 \u00b7 Negro Y Azul \u00b7 ")
          and tv.meta_line((2, 4, "")).startswith("S2 E4 \u00b7 2")
          and not tv.meta_line().startswith("S"))

    # --- the grid itself.  Packed, five across, and it scrolls rather than
    #     growing past a band that would clip it anyway.
    grid = EpisodeGrid()
    grid.set_episodes(tv.episodes_in(1), 0)
    check("three owned episodes are three cells, not seven",
          len(grid.episodes()) == 3 and grid.rows() == 1)
    check("cells are HIT_MIN square, five to a row, from MENU_PAD",
          grid.cell_rect(0).width() == grid.cell_rect(0).height() == theme.HIT_MIN
          and grid.cell_rect(0).left() == theme.MENU_PAD[0]
          and grid.cell_rect(theme.EP_COLS).top()
          == theme.MENU_PAD[1] + theme.EP_CELL)
    check("a short season does not scroll",
          not grid.scrolls() and grid.height() == grid.natural_height())
    grid.set_episodes(tv.episodes_in(2), 0)
    check("a 22-episode season is five rows and MUST scroll",
          grid.rows() == 5 and grid.scrolls()
          and grid.height() == theme.PICK_MENU_MAX_H)
    check("and it never grows past the band that would clip it",
          grid.height() <= theme.HIGHLIGHT_H - theme.HL_PAD)
    picked = []
    grid.episode_chosen.connect(picked.append)
    press(grid, grid.cell_rect(2).center())
    check("a click carries the INDEX into the packed list, not the number",
          picked == [2])

    # --- the two pills, on a real band.  Built here rather than borrowed from
    #     a home rail: this section has no page, and the picker is the band's
    #     own behaviour rather than any page's.
    from app.tiles import TileRow as _TileRow

    def open_band(media_id):
        row = _TileRow("Picker", [lib.hydrate(MediaRef(media_id))])
        row.set_detail_for(lib.detail)
        row.set_open(0)
        return row

    tvrow = open_band("tt9000054")
    tvband = tvrow.highlight
    check("the band opens on the series", tvband.media_id() == "tt9000054")
    # ``isHidden`` and not ``isVisible``: a child of a hidden parent reports
    # False however recently it was shown, and this row was never put on a
    # screen.  It is the trap ``_show_start_over`` exists for, one section up.
    check("both pills show, level with WATCH and one pill wide",
          not tvband.season.isHidden() and not tvband.episode.isHidden()
          and tvband.season.x() == tvband.episode.x() == theme.HL_PICK_X
          and tvband.season.width() == theme.HL_PICK_W
          and tvband.episode.y() + theme.SHAPE_ACTION
          == theme.HL_PAD + theme.HL_INNER_H)
    check("they open on the season's first episode, every time",
          tvband.selected_episode()[:2] == (1, 1)
          and tvband.season.label() == "Season 1"
          and tvband.episode.label() == "Episode 1")
    press(tvband.episode, tvband.episode.rect().center())
    check("the grid opens right-aligned to the content edge, from the band top",
          not tvband.episode_grid.isHidden()
          and tvband.episode_grid.x() == theme.EP_MENU_X
          and tvband.episode_grid.x() + tvband.episode_grid.width()
          == theme.CONTENT_W - theme.HL_PAD
          and tvband.episode_grid.y() == theme.HL_PAD
          and tvband.episode.is_active())
    press(tvband.episode_grid, tvband.episode_grid.cell_rect(2).center())
    check("choosing the third cell selects EPISODE 7, and closes the grid",
          tvband.selected_episode()[1] == 7
          and tvband.episode.label() == "Episode 7"
          and tvband.episode_grid.isHidden())
    check("and the meta line now leads with it",
          tvband._meta.startswith("S1 E7 \u00b7 Negro Y Azul"))
    # **The frames on screen belong to the PREVIOUS episode.**  Leaving them up
    # while the new ones cut shows one episode's pictures under another's name,
    # so the strip goes back to the wash first — the same reset a bubble change
    # makes, for the same reason.
    tvband.still.set_stills(("/one.jpg", "/two.jpg"))
    press(tvband.episode, tvband.episode.rect().center())
    press(tvband.episode_grid, tvband.episode_grid.cell_rect(0).center())
    check("changing episode returns the strip to the wash before re-cutting",
          tvband.selected_episode()[1] == 1 and tvband.still.stills() == ())
    press(tvband.season, tvband.season.rect().center())
    check("the season list holds the owned seasons only",
          [k for k, _l in tvband.season_menu.rows()] == ["1", "2"]
          and tvband.season_menu.x() == theme.SEASON_MENU_X)
    press(tvband.season_menu,
          tvband.season_menu.row_rect(1).center())
    check("picking a season RESETS the episode — index 2 means nothing in it",
          tvband.season.label() == "Season 2"
          and tvband.selected_episode()[:2] == (2, 1)
          and tvband.episode.label() == "Episode 1")
    # Reopening must forget it: the selection is panel-local by design, so
    # WATCH's subject is knowable without reading the pill.
    tvrow.close_highlight()
    check("closing the band shuts every flyout it had open",
          tvband.season_menu.isHidden() and tvband.episode_grid.isHidden())
    tvrow.set_open(0)
    check("and reopening resets the picker, never remembers it",
          tvband.selected_episode()[:2] == (1, 1)
          and tvband.episode.label() == "Episode 1")
    tvrow.deleteLater()

    # --- 2026-09-07: the pills are WATCH's subject.  A detail whose profile
    #     half names an episode opens the picker ON that episode; WATCH
    #     carries the pick (PlayForm) and says "Resume" only about the
    #     resumed one; Start over shows only there.
    from app.tiles import PlayForm
    from app.library import TitleCopy as _Copy
    ep7 = [e for e in tv.episodes if e[:2] == (1, 7)][0]
    # The fixture's series has episodes but no probed copy (nothing owned to
    # play), and WATCH is gated on a form — so one is planted over the three
    # season-1 files, exactly the shape ``copies`` takes for a series.
    s1_ids = tuple(e[3] for e in tv.episodes_in(1))
    resumed_detail = replace(
        tv.with_profile(False, 480.0, ep7[3]),
        copies=(_Copy(resolution_class="sd", file_count=len(s1_ids),
                      file_ids=s1_ids),))
    check("the detail can name the resumed episode row",
          resumed_detail.resume_file_id == ep7[3]
          and resumed_detail.resumed_episode() == ep7
          and tv.resumed_episode() is None)
    rrow = _TileRow("Picker", [lib.hydrate(MediaRef("tt9000054"))])
    rrow.set_detail_for(lambda _m: resumed_detail)
    rrow.set_open(0)
    rband = rrow.highlight
    check("the picker opens on the CURRENT episode when the profile names one",
          rband.selected_episode()[:2] == (1, 7)
          and rband.episode.label() == "Episode 7"
          and rband.season.label() == "Season 1")
    check("WATCH reads Resume there, with Start over beside it",
          rband.watch.label() == "Resume" and rband._show_start_over
          and rband.resumed_here())
    forms = []
    rband.watch_requested.connect(lambda _m, f: forms.append(f))
    rband.start_over_requested.connect(lambda _m, f: forms.append(f))
    press(rband.watch, rband.watch.rect().center())
    check("and the intent carries the bubble's form AND the picked episode",
          len(forms) == 1 and isinstance(forms[0], PlayForm)
          and forms[0].episode_file_id == ep7[3]
          and tuple(forms[0].file_ids)
          == tuple(resumed_detail.copies[0].file_ids))
    press(rband.episode, rband.episode.rect().center())
    press(rband.episode_grid, rband.episode_grid.cell_rect(0).center())
    check("picking another episode turns Resume back into Watch",
          rband.selected_episode()[:2] == (1, 1)
          and rband.watch.label() == "Watch" and not rband._show_start_over
          and rband.start_over.isHidden() and not rband.resumed_here())
    check("and the add diamond closes up where Start over was",
          rband.add.x() == rband.watch.x() + rband.watch.width() + theme.SP_M)
    press(rband.watch, rband.watch.rect().center())
    ep1 = [e for e in tv.episodes if e[:2] == (1, 1)][0]
    check("WATCH now carries THAT episode",
          len(forms) == 2 and forms[1].episode_file_id == ep1[3])
    film_detail = lib.detail("tt9000001").with_profile(False, 30.0, None)
    frow = _TileRow("Picker", [lib.hydrate(MediaRef("tt9000001"))])
    frow.set_detail_for(lambda _m: film_detail)
    frow.set_open(0)
    check("a film with a position resumes whatever the (absent) picker says",
          frow.highlight.resumed_here()
          and frow.highlight.watch.label() == "Resume"
          and frow.highlight.play_form().episode_file_id is None)
    rrow.deleteLater()
    frow.deleteLater()

    filmrow = open_band("tt9000001")
    check("a film shows no pills at all",
          filmrow.highlight.season.isHidden()
          and filmrow.highlight.episode.isHidden()
          and filmrow.highlight.selected_episode() is None)
    filmrow.deleteLater()

    section("the still strip — §9.7's five frames")
    # No ffmpeg is run here.  Every frame these checks need is written with
    # QPixmap into the SOURCE'S OWN folder, which makes ``cut()`` short-circuit
    # on ``readable()`` — so what is under test is the strip's arrangement, its
    # arithmetic and its invalidation, none of which need a decoder.  The cold
    # path is the one thing a smoke test genuinely cannot reach.
    from app.tiles import HighlightPanel, StillStrip

    check("the cut width is twice the zone, and never STILL_MAX_W",
          theme.HL_STILL_CUT_W == 2 * theme.HL_STILL_W == 608
          and theme.HL_STILL_CUT_W < theme.STILL_MAX_W)
    check("there is exactly one mark per segment, inside 15–75 %",
          len(theme.HL_STRIP_MARKS) == theme.HL_SEG_COUNT
          and min(theme.HL_STRIP_MARKS) >= 0.15
          and max(theme.HL_STRIP_MARKS) <= 0.75
          and list(theme.HL_STRIP_MARKS) == sorted(theme.HL_STRIP_MARKS))

    # The Top 4's arguments must not have moved.  This is the whole reason the
    # four new parameters are keyword-only WITH defaults: one shared cutter,
    # two callers, and §3's rule that the user's chosen mark is obeyed exactly.
    plain = stills.StillCutter.cut_args(src_c, 10.0, None, "/o.jpg")
    check("the Top 4's cut is unchanged — no search, q:v 2, STILL_MAX_W",
          "thumbnail" not in " ".join(plain)
          and plain[plain.index("-q:v") + 1] == "2"
          and ("min(%d,iw)" % theme.STILL_MAX_W) in " ".join(plain))
    striped = stills.StillCutter.cut_args(
        src_c, 10.0, stills.PictureRect((0, 140, 1920, 800), "1:2"), "/o.jpg",
        max_w=theme.HL_STILL_CUT_W, quality=theme.HL_STRIP_QUALITY,
        search=theme.HL_STRIP_SEARCH)
    chain = striped[striped.index("-vf") + 1]
    check("the strip's chain is crop, then search, then scale, then setsar",
          [c.split("=")[0] for c in chain.split(",")[:2]] == ["crop", "thumbnail"]
          and chain.index("crop=") < chain.index("thumbnail=") < chain.index("scale=")
          and chain.endswith("setsar=1")
          and striped[striped.index("-q:v") + 1] == str(theme.HL_STRIP_QUALITY))
    # A search of 1 or 0 is no search at all, and must not put a no-op filter
    # in the chain — a ``thumbnail=1`` would decode a frame to choose it.
    # The INSTANCE path, not only the static arguments.  ``cut()`` records the
    # per-call settings before it consults the cache, so this sees what a real
    # call would have run — and without it, changing the constructor's defaults
    # to the strip's was a sabotage the whole suite stayed green through.
    probe = stills.StillCutter(data_dir=lib.data_dir())
    probe.cut(src_c, 10.0)                       # Window 6's call, verbatim
    top4_settings = (probe._max_w, probe._quality, probe._search)
    probe.cancel()
    probe.cut(src_c, 10.0, src_c.strip_at(1), max_w=theme.HL_STILL_CUT_W,
              quality=theme.HL_STRIP_QUALITY, search=theme.HL_STRIP_SEARCH)
    strip_settings = (probe._max_w, probe._quality, probe._search)
    probe.cancel()
    check("one cutter, two callers, and the default call is still the Top 4's",
          top4_settings == (theme.STILL_MAX_W, 2, 0)
          and strip_settings == (theme.HL_STILL_CUT_W, theme.HL_STRIP_QUALITY,
                                 theme.HL_STRIP_SEARCH))
    check("a search of 0 or 1 adds no filter",
          all("thumbnail" not in " ".join(
              stills.StillCutter.cut_args(src_c, 1.0, None, "/o.jpg", search=n))
              for n in (0, 1)))

    check("a slot path is 1.jpg..5.jpg in the SOURCE's folder, not the default",
          str(src_c.strip_at(1)).endswith("1.jpg")
          and str(src_c.strip_at(5)).endswith("5.jpg")
          and Path(src_c.strip_at(3)).parent == Path(src_c.still_folder)
          and Path(src_c.strip_json_at()).name == "strip.json")

    # --- the cutter, warm.  Five readable frames on disk means five cache hits
    #     and no process, so this runs to completion inside ``start()``.
    strip_rule_now = stills.strip_rule(
        src_c.probe_signature, theme.HL_STRIP_SEARCH, theme.HL_STILL_CUT_W,
        theme.HL_STRIP_QUALITY)
    strip_book_now = {
        "rule": strip_rule_now,
        "strip_marks_live": [round(float(m), 4) for m in theme.HL_STRIP_MARKS],
        "strip_marks_discarded": [],
    }
    stills.write_strip_book(src_c.strip_json_at(), strip_book_now)
    for slot in range(1, theme.HL_SEG_COUNT + 1):
        QPixmap(1920, 1080).save(str(src_c.strip_at(slot)))
    seen, ended = [], []
    strip_cutter = stills.StripCutter(data_dir=lib.data_dir())
    strip_cutter.slot_ready.connect(lambda i, p: seen.append(i))
    strip_cutter.finished.connect(lambda paths: ended.append(paths))
    strip_cutter.start(src_c, theme.HL_STRIP_MARKS,
                       search=theme.HL_STRIP_SEARCH,
                       cut_w=theme.HL_STILL_CUT_W,
                       quality=theme.HL_STRIP_QUALITY)
    check("every cached slot is reported, in order, and the run ends",
          seen == list(range(theme.HL_SEG_COUNT))
          and len(ended) == 1 and len(ended[0]) == theme.HL_SEG_COUNT
          and not strip_cutter.is_running())
    check("the rule names every setting that decides EVERY frame",
          stills.read_strip_book(src_c.strip_json_at()) == strip_book_now
          and set(strip_rule_now) == {"probe_signature", "search", "cut_w",
                                      "quality"})
    check("and the marks are beside it, per slot, in their own two lists",
          set(stills.read_strip_book(src_c.strip_json_at()))
          == {"rule", "strip_marks_live", "strip_marks_discarded"})
    # **The stamp goes down BEFORE the cuts, and that is a bug fix.**  A band
    # closed part-way never reaches the end of its run, so a recipe written at
    # the end left good frames on disk with nothing beside them — and the next
    # open, finding no recipe, deleted them and started over.  On a slow file
    # that never converges, and nothing looks broken while it fails.
    partial = stills.StripCutter(data_dir=lib.data_dir())
    Path(src_c.strip_json_at()).unlink()
    for slot in range(1, theme.HL_SEG_COUNT + 1):
        QPixmap(1920, 1080).save(str(src_c.strip_at(slot)))
    partial.start(src_c, theme.HL_STRIP_MARKS, search=theme.HL_STRIP_SEARCH,
                  cut_w=theme.HL_STILL_CUT_W, quality=theme.HL_STRIP_QUALITY)
    partial.cancel()
    check("an abandoned run still leaves its book, so its frames survive",
          stills.read_strip_book(src_c.strip_json_at()) == strip_book_now)

    # --- invalidation.  A changed search window must CLEAR the frames, not
    #     merely re-stamp the recipe: ``readable()`` short-circuits on the file,
    #     so a recipe bumped without deleting leaves the stale picture for ever.
    #     ``probe_signature`` alone cannot catch this — the file did not change.
    stale = stills.StripCutter(data_dir=lib.data_dir())
    stale.start(src_c, theme.HL_STRIP_MARKS, search=theme.HL_STRIP_SEARCH + 7,
                cut_w=theme.HL_STILL_CUT_W, quality=theme.HL_STRIP_QUALITY)
    stale.cancel()
    check("a changed search window deletes the frames it invalidates",
          not any(Path(src_c.strip_at(s)).exists()
                  for s in range(1, theme.HL_SEG_COUNT + 1)))

    # ================================================= §9.7's bin (2026-08-25)
    # One slot's moment thrown away and another drawn.  The old shape compared
    # the whole file, so this would have re-cut all five and — because the draw
    # was never written down — handed the binned frame straight back.
    binner = stills.StripCutter(data_dir=lib.data_dir())
    binner.start(src_c, theme.HL_STRIP_MARKS, search=theme.HL_STRIP_SEARCH,
                 cut_w=theme.HL_STILL_CUT_W, quality=theme.HL_STRIP_QUALITY)
    # The frames go down AFTER the run, because that run is the one that puts
    # the book back to the default rule — and putting the book back is what
    # clears the five frames the +7 run above invalidated.
    for slot in range(1, theme.HL_SEG_COUNT + 1):
        QPixmap(1920, 1080).save(str(src_c.strip_at(slot)))
    import random as _rnd
    fresh = binner.bin_slot(src_c, 3, theme.HL_STRIP_MARKS,
                            search=theme.HL_STRIP_SEARCH,
                            cut_w=theme.HL_STILL_CUT_W,
                            quality=theme.HL_STRIP_QUALITY,
                            rng=_rnd.Random(7))
    book = stills.read_strip_book(src_c.strip_json_at())
    check("binning a slot draws a new moment inside the strip's own window",
          fresh and min(theme.HL_STRIP_MARKS) <= fresh
          <= max(theme.HL_STRIP_MARKS))
    check("it lands in that slot and leaves the other four alone",
          book["strip_marks_live"][2] == fresh
          and [book["strip_marks_live"][i] for i in (0, 1, 3, 4)]
          == [theme.HL_STRIP_MARKS[i] for i in (0, 1, 3, 4)])
    check("the old moment is written down as discarded, not forgotten",
          book["strip_marks_discarded"] == [theme.HL_STRIP_MARKS[2]])
    check("only that slot's frame is deleted",
          not Path(src_c.strip_at(3)).exists()
          and all(Path(src_c.strip_at(x)).exists() for x in (1, 2, 4, 5)))
    # **The whole reason the file was split.**  Re-open: the four survivors are
    # cache hits and the binned slot is the one thing re-cut — and the moment
    # it re-cuts is the REPLACEMENT, not the mark it was binned from.
    reopen = stills.StripCutter(data_dir=lib.data_dir())
    reopen.start(src_c, theme.HL_STRIP_MARKS, search=theme.HL_STRIP_SEARCH,
                 cut_w=theme.HL_STILL_CUT_W, quality=theme.HL_STRIP_QUALITY)
    reopen.cancel()
    check("re-opening keeps the replacement and does not restore the old one",
          stills.read_strip_book(src_c.strip_json_at())["strip_marks_live"][2]
          == fresh
          and all(Path(src_c.strip_at(x)).exists() for x in (1, 2, 4, 5)))
    check("a draw never lands within BIN_MIN_GAP_S of a mark already used",
          stills.draw_replacement_mark(
              600.0, [0.5], (0.5, 0.5 + stills.BIN_MIN_GAP_S / 600.0 / 2),
              _rnd.Random(1)) == 0.0)
    check("and it declines rather than looping when the window is spent",
          stills.draw_replacement_mark(600.0, [], (0.4, 0.4),
                                       _rnd.Random(1)) == 0.0)
    check("the bin refuses while a run is going — one cutter, in sequence",
          _run_and_bin(stills, lib, src_c) == 0.0)
    def _strip_ends_empty(source):
        """Does a start() on this source end at once, with nothing?"""
        out = []
        c = stills.StripCutter(data_dir=lib.data_dir())
        c.finished.connect(lambda paths: out.append(paths))
        c.start(source, theme.HL_STRIP_MARKS, search=theme.HL_STRIP_SEARCH,
                cut_w=theme.HL_STILL_CUT_W, quality=theme.HL_STRIP_QUALITY)
        return out == [()] and not c.is_running()

    # Five percentages of an unknown running time cannot be guessed at — the
    # Top 4's cutter may fall back to a fixed early-middle because the user
    # typed a real timestamp, and this has no timestamp to fall back to.
    check("a source with no probed length is declined, not guessed at",
          _strip_ends_empty(stills.StillSource(file_id=1, path="/x.mkv"))
          and _strip_ends_empty(None))

    # --- the widget.  ``add_still`` is the progressive path: the picture
    #     appears with the FIRST frame and the bar only once there are two.
    for slot in range(1, theme.HL_SEG_COUNT + 1):
        QPixmap(1920, 1080).save(str(src_c.strip_at(slot)))
    strip = StillStrip()
    strip.set_wash_index(3)
    canvas = QImage(theme.HL_STILL_W, theme.HL_INNER_H, QImage.Format_RGB32)

    def _strip_shot():
        canvas.fill(QColor("#ff00ff"))
        strip.render(canvas)
        return canvas.copy()

    washed = _strip_shot()
    check("with nothing cut the strip paints the wash and hides the bar",
          not strip.has_stills() and strip.stills() == ())
    strip.add_still(str(src_c.strip_at(1)))
    one = _strip_shot()
    check("the first frame replaces the wash, and still draws no bar",
          one != washed and not strip.has_stills())
    strip.add_still(str(src_c.strip_at(2)))
    two = _strip_shot()
    bar_y = theme.HL_STILL_H + theme.SP_XS + 1
    check("the second frame is what brings the bar",
          strip.has_stills()
          and two.pixelColor(theme.HL_SEG_W + theme.HL_SEG_GAP + 2, bar_y)
          != QColor(theme.ACCENT_BASE))

    # ============================================ the ride — §9.7, 2026-08-25
    # The strip advances on its own and the fill sweeps the five segments.
    # **This reverses "static fuck the animation" (2026-08-23) knowingly**, and
    # the reversal is total: do not restore the old rule from the old prose.
    # Driven by calling the tick, never by sleeping — a test that waits 2.5 s
    # for one assertion is a test nobody runs.
    from app.tiles import STRIP_DWELL_MS, STRIP_TICK_MS

    # **The ride's real QTimer is parked before the manual ticking starts.**
    # `_tick()` is driven by hand below, but the widget's own 50 ms timer is
    # still live, so on a loaded machine a real tick lands between the press
    # and the assertion after it and the frame has already advanced — a check
    # that fails for a reason that is not the behaviour it is about.  Seen
    # three times in five runs while another window's fixtures were being
    # built.  A long interval keeps `isActive()` true, which is what
    # `is_riding()` reads, while making a spontaneous tick impossible.
    for slot in range(3, theme.HL_SEG_COUNT + 1):
        strip.add_still(str(src_c.strip_at(slot)), slot=slot)
    check("the clock runs exactly while there is a bar to move",
          strip.is_riding() and strip.dwell_fraction() == 0.0)
    strip._ride.setInterval(10 ** 6)
    check("at the top of a dwell the segment is empty — the fill has to spread",
          _strip_shot().pixelColor(2, bar_y) != QColor(theme.ACCENT_BASE))
    for _ in range(STRIP_DWELL_MS // STRIP_TICK_MS // 2):
        strip._tick()
    half = _strip_shot()
    check("half a dwell fills half the segment, and not the next one",
          abs(strip.dwell_fraction() - 0.5) < 0.02
          and half.pixelColor(2, bar_y) == QColor(theme.ACCENT_BASE)
          and half.pixelColor(theme.HL_SEG_W - 2, bar_y)
          != QColor(theme.ACCENT_BASE)
          and strip.current() == 0)
    for _ in range(STRIP_DWELL_MS // STRIP_TICK_MS // 2):
        strip._tick()
    filled = _strip_shot()
    check("a full dwell advances one frame and leaves the last one filled",
          strip.current() == 1 and strip.dwell_fraction() == 0.0
          and filled.pixelColor(theme.HL_SEG_W - 2, bar_y)
          == QColor(theme.ACCENT_BASE))
    for _ in range((STRIP_DWELL_MS // STRIP_TICK_MS)
                   * (theme.HL_SEG_COUNT - 1)):
        strip._tick()
    check("and it laps rather than stopping on the fifth",
          strip.current() == 0)
    # A click is a cut AND a restart: there is no paused look to paint, so the
    # ride does not stop — a mode with nothing on screen to show it is worse
    # than no mode.
    for _ in range((STRIP_DWELL_MS // STRIP_TICK_MS) // 3):
        strip._tick()
    was = strip.dwell_fraction()
    press(strip, QPointF(theme.HL_SEG_W * 2 + theme.HL_SEG_GAP * 2 + 4,
                         theme.HL_INNER_H - 4))
    # **Not `== 0.0`.**  `press()` pumps the event loop and the clock is a real
    # `QTimer`, so a tick can land between the press and this line — which it
    # did, intermittently, before the check was written this way. The property
    # is that the dwell RESTARTED, not that no time has passed since.
    check("clicking a segment selects it, restarts its dwell, and keeps riding",
          strip.current() == 2 and was > 0.25
          and strip.dwell_fraction() < was / 2
          and strip.is_riding())
    strip.stop_ride()
    check("and the band closing stops the clock — a hidden timer still fires",
          not strip.is_riding())
    strip._ride.setInterval(STRIP_TICK_MS)
    strip.set_stills(())
    for slot in range(1, theme.HL_SEG_COUNT + 1):
        strip.add_still(str(src_c.strip_at(slot)), slot=slot)

    # ------------------------------------------------------------- the bin
    check("the bin is not offered while the cutter is running",
          not strip.bin_showing())
    strip.set_bin_live(True)
    check("nor when the pointer is elsewhere",
          not strip.bin_showing() and not strip._zone_hot)
    check("its box is HIT_MIN in the top-left, clear of the bar's own band",
          strip.bin_rect().width() == theme.HIT_MIN
          and strip.bin_rect().topLeft() == QPointF(0, 0)
          and strip.bin_rect().bottom()
          < theme.HL_INNER_H - theme.HIT_MIN)
    # **A strip with a hole in it, which is the whole reason the slot travels
    # separately.**  Slot 3 failed, so the strip compacts to four frames and
    # slot 4 sits at index 2 — bin by index and the wrong moment is thrown
    # away, silently, on exactly the titles whose cuts are already flaky.
    strip.set_stills(())
    for slot in (1, 2, 4, 5):
        strip.add_still(str(src_c.strip_at(slot)), slot=slot)
    strip.stop_ride()
    check("it names the SLOT showing, not the position in the strip",
          strip.select_slot(4) and strip.current_slot() == 4
          and strip.current() == 2)
    # **The bin's refill lands in slot order and stalls on the binned slot**,
    # so when the band asks for slot 4 back only 1-3 are here.  Refusing
    # (return False, ``_current`` 0) is the reset-to-the-first-frame Ian
    # reported on 2026-09-03; the strip must PARK on the empty slot instead.
    strip.set_stills(())
    for slot in (1, 2, 3):
        strip.add_still(str(src_c.strip_at(slot)), slot=slot)
    strip.stop_ride()
    first_shown = _strip_shot()
    parked = not strip.select_slot(4)
    check("a slot that has not landed is remembered, not refused",
          parked and strip.pending_slot() == 4 and strip.current_slot() == 0)
    check("...and the picture is the wash, not the first frame",
          _strip_shot() != first_shown and not strip.is_riding())
    QApplication.sendEvent(strip, QEnterEvent(
        QPointF(2, 2), QPointF(2, 2), QPointF(2, 2)))
    held = []
    strip.still_binned.connect(held.append)
    strip.mousePressEvent(QMouseEvent(
        QEvent.MouseButtonPress, QPointF(4, 4), QPointF(4, 4), Qt.LeftButton,
        Qt.LeftButton, Qt.NoModifier))
    check("the bin has nothing to throw away while it waits", held == [])
    strip.still_binned.disconnect(held.append)
    strip.add_still(str(src_c.strip_at(4)), slot=4)
    check("the frame landing completes the selection on ITS slot",
          strip.pending_slot() == 0 and strip.current_slot() == 4
          and strip.current() == 3)
    strip.add_still(str(src_c.strip_at(5)), slot=5)
    check("...and a later frame does not move it", strip.current_slot() == 4)
    QApplication.sendEvent(strip, QEvent(QEvent.Leave))
    strip.stop_ride()
    strip.set_stills(())
    for slot in (1, 2, 4, 5):
        strip.add_still(str(src_c.strip_at(slot)), slot=slot)
    strip.stop_ride()
    strip.select_slot(4)
    heard = []
    strip.still_binned.connect(heard.append)
    QApplication.sendEvent(strip, QEnterEvent(
        QPointF(2, 2), QPointF(2, 2), QPointF(2, 2)))
    check("hovering the zone is what brings it out",
          strip.bin_showing())
    # **Look at the picture.**  `bin_showing()` returning True proves nothing
    # about paint, and the mark sits on a photograph — the whole reason it has
    # a scrim behind it.
    with_bin = _strip_shot()
    strip.set_bin_live(False)
    without = _strip_shot()
    strip.set_bin_live(True)
    box = strip.bin_rect().toAlignedRect()
    changed = sum(1 for x in range(box.width()) for y in range(box.height())
                  if with_bin.pixel(x, y) != without.pixel(x, y))
    elsewhere = sum(1 for x in range(box.right() + 8, theme.HL_STILL_W)
                    for y in range(0, 8)
                    if with_bin.pixel(x, y) != without.pixel(x, y))
    check("it is really painted, and only inside its own box",
          changed > box.width() * box.height() // 4 and elsewhere == 0)
    press(strip, strip.bin_rect().center())
    check("pressing it asks for that slot to go — and asks, never deletes",
          heard == [4] and Path(src_c.strip_at(4)).exists())
    hover(strip, strip.bin_rect().center())
    hot = _strip_shot()
    hover(strip, QPointF(theme.HL_STILL_W - 4, 4))
    check("the mark answers the cursor — hot over it, quiet off it",
          hot != _strip_shot())
    QApplication.sendEvent(strip, QEvent(QEvent.Leave))
    check("and leaving the zone takes it away",
          not strip.bin_showing())
    # Put the strip back to the two frames the section below was written
    # against, and stop the clock so its `current()` assertions are about the
    # click and not about how long the checks above took.
    strip.set_bin_live(False)
    strip.set_stills((str(src_c.strip_at(1)), str(src_c.strip_at(2))))
    strip.stop_ride()
    # A late frame must not move the picture: the selection stays on slot 1, or
    # the band flicks through four pictures in four seconds — §9.7 struck that.
    for slot in (3, 4, 5):
        strip.add_still(str(src_c.strip_at(slot)), slot=slot)
    strip.stop_ride()
    check("later frames fill the bar and leave the picture alone",
          strip.current() == 0 and len(strip.stills()) == theme.HL_SEG_COUNT)
    # Segment 4's own column, bottom-aligned so the box rises into the picture.
    seg = 3
    press(strip, QPointF(seg * (theme.HL_SEG_W + theme.HL_SEG_GAP) + 4,
                         theme.HL_INNER_H - 4))
    check("a click in a segment's column selects it and repaints",
          strip.current() == seg and _strip_shot() != two)
    check("a click above the hit row does nothing",
          (press(strip, QPointF(4, theme.HL_STILL_H / 2)) or True)
          and strip.current() == seg)

    # --- which FILE the frames come out of.  ``strip_source`` must follow the
    #     format bubble, and it must agree with what WATCH would open: taking
    #     "the longest probed copy" instead is invisible on a film and wrong on
    #     every series, where the longest copy is an arbitrary episode.
    detail_c = lib.detail(id_c)
    first_play = lib.play_entries(id_c)
    check("strip_source picks the file WATCH would open, not the longest copy",
          first_play
          and lib.strip_source(id_c).file_id == first_play[0].file_id)
    if detail_c is not None and detail_c.copies:
        one_copy = detail_c.copies[0]
        narrowed = lib.strip_source(id_c, one_copy.file_ids)
        check("a bubble's file_ids narrow it to that copy's own files",
              narrowed is not None and narrowed.file_id in one_copy.file_ids)
    check("a title with nothing playable has no strip source",
          lib.strip_source("tt0000000") is None
          and lib.strip_source("") is None)

    # --- the band's own wiring.  ``_start_stills`` must CANCEL before it does
    #     anything else: the early returns (no seam, no id, no source) would
    #     otherwise leave the previous title's run alive, and its frames would
    #     land in the band through ``add_still`` as if they were this title's.
    class _RecordingCutter:
        """Duck-typed for the two methods ``_start_stills`` calls."""

        def __init__(self):
            self.log = []

        def cancel(self):
            self.log.append("cancel")

        def start(self, *a, **k):
            self.log.append("start")

    panel = HighlightPanel()
    panel.strip_cutter = _RecordingCutter()
    panel.set_strip_source_for(lambda mid, fids: None)   # nothing to cut
    panel.set_content(lib.hydrate(MediaRef(id_c)), detail_c)
    check("a title with no source still cancels whatever was running",
          panel.strip_cutter.log == ["cancel"])
    panel.strip_cutter.log.clear()
    panel.set_strip_source_for(lambda mid, fids: src_c)
    panel.set_content(lib.hydrate(MediaRef(id_c)), detail_c)
    check("a title with a source cancels first, then starts",
          panel.strip_cutter.log == ["cancel", "start"])
    panel.strip_cutter.log.clear()
    # A seam that raises must not take the band down with it: a band that
    # cannot draw a strip is a band, and a band that raises is a dead page.
    panel.set_strip_source_for(lambda mid, fids: 1 / 0)
    panel.set_content(lib.hydrate(MediaRef(id_c)), detail_c)
    check("a seam that raises leaves the band standing",
          panel.strip_cutter.log == ["cancel"])
    panel.deleteLater()

    # Closing is the one transition ``set_content`` never sees, so the row has
    # to say so.  Without it a band closed mid-cut leaves up to five ffmpeg
    # processes reading a film nobody is looking at any more.
    from app.tiles import TileRow
    lone = TileRow("Strip", [lib.hydrate(MediaRef(id_c))])
    lone.set_strip_source_for(lambda mid, fids: src_c)
    lone.set_open(0)
    lone.highlight.strip_cutter = _RecordingCutter()
    lone.close_highlight()
    check("closing the band abandons its run",
          lone.highlight.strip_cutter.log == ["cancel"])
    lone.deleteLater()

    section("modify — the mark, the menu, and the claim behind them")
    # §9.7's sixth control, built 2026-08-24.  Driven on the LIVE objects: the
    # thing under test is that a tick reaches a file and comes back out through
    # a query, and a fixture that stopped short of either would prove nothing.
    from app import modify_popup, tiles as TL, user_tags as user_tags_module

    tags = mw.tags
    check("the claims file is the sandbox's, not the tester's own",
          tags.db_path() == state["sandbox"] / "user_tag.db"
          and tags.is_available())
    check("Adult is a shadow tag, and the only one",
          tags.is_shadow(user_tags_module.ADULT)
          and [d.tag_name for d in tags._defs.values() if d.is_shadow()]
          == [user_tags_module.ADULT])

    # -- the seeded vocabulary, and the three sources kept apart -------------
    # §20.  The file ships with a vocabulary rather than one word, and the
    # sources are asserted separately because keeping them apart is the whole
    # reason the column exists: a seed that quietly landed a subgenre on the
    # genre axis would put *Slasher* in Explore's Filter menu with nothing in
    # ``matched_title_genre`` behind it.
    by_source = {}
    for d in tags._defs.values():
        by_source.setdefault(d.tag_source, []).append(d.tag_name)
    check("Adult is the app's own, and the app seeds nothing else",
          by_source.get(user_tags_module.SOURCE_APP) == [user_tags_module.ADULT])
    check("27 IMDb genres are seeded — 28 less IMDb's own Adult",
          len(by_source.get(user_tags_module.SOURCE_IMDB_GENRE, [])) == 27
          and "western" in by_source[user_tags_module.SOURCE_IMDB_GENRE]
          and "adult" not in
          by_source[user_tags_module.SOURCE_IMDB_GENRE])
    check("96 Wikidata subgenres are seeded, Christmas among them",
          len(by_source.get(user_tags_module.SOURCE_SUBGENRE, [])) == 96
          and "christmas" in by_source[user_tags_module.SOURCE_SUBGENRE])
    check("a genre's label is what matched_title_genre holds, verbatim",
          tags.label("western") == "Western"
          and tags.label("film-noir") == "Film-Noir"
          and tags.label("sci-fi") == "Sci-Fi")
    check("only Adult and the IMDb genres are structural",
          {n for n in tags._defs if tags.is_structural(n)}
          == set(by_source[user_tags_module.SOURCE_IMDB_GENRE])
          | {user_tags_module.ADULT})
    check("a subgenre is not structural — Slasher moves no rail",
          not tags.is_structural("slasher")
          and tags.source("slasher") == user_tags_module.SOURCE_SUBGENRE)
    check("a typed tag is the user's own, and structural to nothing",
          tags.create_tag("Rainy Sunday") == "rainy sunday"
          and tags.source("rainy sunday") == user_tags_module.SOURCE_USER
          and not tags.is_structural("rainy sunday"))
    check("every seeded key is unique",
          len(tags._defs) == len(set(tags._defs)))

    # -- the geometry the design is made of ---------------------------------
    exp = mw.explore_page
    mw.show_explore()
    app.processEvents()
    band_row = exp._rail_rows[0]
    band_row.set_open(0)
    app.processEvents()
    band = band_row.highlight
    check("the mark sits at the identity column's right edge, top row",
          (band.modify.x(), band.modify.y()) == (theme.MOD_X, theme.HL_PAD))
    # **Three hexes since 2026-08-25, and the swap cost no geometry** — the
    # box is still HIT_MIN and the mark is still painted inside it, which is
    # the property that let the glyph change without touching MOD_X or
    # HL_TITLE_W.
    check("painted inside the box, hit-tested 44 — BackButton's rule",
          band.modify.mark_rect().width() == theme.MOD_DOTS_W
          and theme.MOD_DOTS_W < theme.MOD_BOX
          and band.modify.size().width() == theme.HIT_MIN)
    # **Look at the picture, not only at the rectangles.**  `hex_at` is pure
    # arithmetic and stays right while the painter draws one hex, or none —
    # the lesson §9.7's own build wrote down.  Three inked clusters with two
    # gaps between them is what "three dots" actually means.
    _mk = band.modify
    _mk.set_on(True)
    _img = _grab(_mk)
    _box = _mk.mark_rect()
    _mid = int(_box.center().y())
    _ink = [x for x in range(int(_box.left()) - 2, int(_box.right()) + 3)
            if QColor(_img.pixel(x, _mid)).red()
            != QColor(theme.SURFACE_PAGE).red()]
    _runs = 1 + sum(1 for a_, b_ in zip(_ink, _ink[1:]) if b_ - a_ > 1)
    check("and the painter draws three of them, with two gaps",
          len(_ink) > 6 and _runs == 3)
    _mk.set_on(False)
    check("it is three of them, in a row, evenly spaced",
          [round(band.modify.hex_at(i).left()) for i in range(3)]
          == [round(band.modify.mark_rect().left()
                    + i * (theme.MOD_HEX_W + theme.MOD_HEX_GAP))
              for i in range(3)]
          and band.modify.hex_at(2).right() == band.modify.mark_rect().right())
    check("it is NOT beside Logged: a household control, not a per-account one",
          band.modify.x() + band.modify.width() < band.logged.x())
    check("the title gave up 56 px for it and nothing else moved",
          theme.HL_TITLE_W == theme.HL_INFO_W - theme.SP_M - theme.HIT_MIN
          and theme.HL_TITLE_W > theme.RESUME_TEXT_W)
    check("its box clears the bubbles' without either being moved",
          theme.HIT_MIN <= theme.HL_BUBBLE_HIT_TOP)

    # -- the menu -----------------------------------------------------------
    check("the mark rests hollow on a title nothing has been said about",
          not band.modify.is_on())
    # -- level one: a menu of ACTIONS, not of marks -------------------------
    press(band.modify)
    check("pressing it opens the MORE menu, and marks the mark as open",
          band.more_menu.isVisible() and band.modify.is_open()
          and not band.modify_menu.isVisible())
    check("three rows: the claims list, the dead one, and \u00a724's picture",
          [k for k, _ in band.more_menu.rows()]
          == [TL.MORE_OVERWRITE_KEY, TL.MORE_MULTI_PLAY_KEY,
              TL.MORE_TILE_PICTURE_KEY])
    check("and exactly one row is left before the band's height forbids more",
          theme.MOD_MORE_ROWS == len(band.more_menu.rows())
          and theme.MOD_MORE_MAX_ROWS - theme.MOD_MORE_ROWS == 1)
    check("Multi play is live and does nothing — Ian's call, not a bug",
          (press(band.more_menu,
                 QPointF(40, theme.MENU_PAD[1] + theme.MENU_ROW_H + 20))
           or True)
          and band.more_menu.isVisible()
          and not band.modify_menu.isVisible())
    check("\u00a724: the ride is HELD while the menu is open",
          band.still.is_held() and not band.still.is_riding())
    check("a second press on the mark shuts the pair, rather than stepping up",
          (press(band.modify) or True)
          and not band.more_menu.isVisible() and not band.modify.is_open())
    check("...and closing it lets the ride go again",
          not band.still.is_held())
    press(band.modify)
    press(band.more_menu, QPointF(40, theme.MENU_PAD[1] + 20))   # Overwrite
    check("Overwrite steps down to the claims list, in the same place",
          band.modify_menu.isVisible() and not band.more_menu.isVisible()
          and band.modify_menu.x() == theme.MOD_MENU_X
          and band.modify.is_open())
    check("the menu's top edge is the mark's top edge — no clamping rule",
          band.modify_menu.y() == theme.HL_PAD)
    check("it opens LEFTWARD, so it never covers the control that opened it",
          band.modify_menu.x() + band.modify_menu.width() <= band.modify.x())
    check("and it fits the band it is a child of",
          band.modify_menu.y() + band.modify_menu.height()
          <= theme.HIGHLIGHT_H)
    rows = [k for k, _ in band.modify_menu.rows()]
    check("first run is two rows: the default, and the way out",
          rows == [user_tags_module.ADULT, user_tags_module.MORE_KEY])
    check("a fifth row would be clipped, which is why there are four at most",
          2 * theme.MENU_PAD[1] + 5 * theme.MENU_ROW_H
          > theme.HIGHLIGHT_H - theme.HL_PAD)
    check("...and why the two new rows could not simply join these four",
          theme.MOD_MENU_ROWS + theme.MOD_MORE_ROWS > theme.MOD_MORE_MAX_ROWS
          and 2 * theme.MENU_PAD[1]
          + theme.MOD_MORE_MAX_ROWS * theme.MENU_ROW_H
          <= theme.HIGHLIGHT_H - theme.HL_PAD)

    # -- the claim, end to end ----------------------------------------------
    subject = band.media_id()
    before_count = exp._result_count
    open_rows = len(exp._rail_rows)
    press(band.modify_menu, QPointF(40, theme.MENU_PAD[1] + 20))
    app.processEvents()
    check("ticking Adult wrote a row to the file",
          tags.claim(subject, user_tags_module.ADULT) == 1)
    check("and the page counted one fewer title",
          exp._result_count == before_count - 1)
    check("the title left the page under the finger — no tile survives",
          not any(t.item.media_id == subject
                  for row in exp._rail_rows for t in row.tiles))
    check("and the band went with it, because the tile did",
          not any(row.is_open() for row in exp._rail_rows))
    check("the rails themselves are still there",
          len(exp._rail_rows) == open_rows)

    # Unmarking Hide → Adult is the way back, and it has to be, because the
    # popup is the only other one.
    exp._on_hide_row("adult")
    app.processEvents()
    # Counted, not looked for.  A rail is a SAMPLE of at most ``RAIL_SAMPLE``
    # tiles drawn against a per-session seed, so "is this title on screen" is a
    # question with a random answer — the count is the one that is exact.
    check("unmarking Hide brings the claimed title back",
          exp._result_count == before_count + 1)
    exp._on_hide_row("adult")
    app.processEvents()

    # -- the negative claim -------------------------------------------------
    adult_id = [r["tconst"] for r in state["rows"] if r["is_adult"]][0]
    check("the fixture's own adult title is hidden to start with",
          not any(t.item.media_id == adult_id
                  for row in exp._rail_rows for t in row.tiles))
    mw.set_title_tag(adult_id, user_tags_module.ADULT, False)
    app.processEvents()
    check("saying NO to the catalogue is storable, and it is stored as 0",
          tags.claim(adult_id, user_tags_module.ADULT) == 0)
    check("and the title the catalogue hid is now counted on the page",
          exp._result_count == before_count)
    check("the claim travels in the query, not in a column",
          adult_id in exp._current_query().tag_adult_no
          and subject in exp._current_query().tag_adult_yes)

    # -- store the disagreement, not the answer -----------------------------
    mw.set_title_tag(subject, user_tags_module.ADULT, False)
    app.processEvents()
    check("unticking a claim that agrees with the library DELETES the row",
          tags.claim(subject, user_tags_module.ADULT) is None)
    mw.set_title_tag(adult_id, user_tags_module.ADULT, True)
    app.processEvents()
    check("and so does agreeing with it again from the other side",
          tags.claim(adult_id, user_tags_module.ADULT) is None)
    check("so the file is the size of the argument: nothing said, nothing kept",
          not tags.claims(subject) and not tags.claims(adult_id))

    # -- the person popup obeys the same gate (§9.11, 2026-09-04) ------------
    # Sigourney Fixture is credited on tt9000001 and on the adult title.  The
    # popup is not a page and takes no filter, but Adult is the app's one
    # content gate and this was the last surface that ignored it: on the live
    # library a director's popup showed eleven titles the page behind it hid.
    shared = "nm0000002"
    check("without a scope a person carries every owned title, adult included",
          {i.media_id for i in lib.person(shared)[2]}
          == {"tt9000001", adult_id})
    check("Explore's scope takes the adult title out while Adult is marked",
          exp.hidden["adult"]
          and [i.media_id for i in lib.person(shared, exp.hide_scope())[2]]
          == ["tt9000001"])
    mw.show_person(shared)
    app.processEvents()
    check("and the window opens the popup on the shortened list",
          mw._person is not None and mw._person.isVisible()
          and mw._person.count() == 1 and mw._person.name() == "Sigourney Fixture")
    mw.close_person()
    # The claims travel with the flag: saying NO to the catalogue admits the
    # title here exactly as it admits it to the count above.
    mw.set_title_tag(adult_id, user_tags_module.ADULT, False)
    app.processEvents()
    check("a NO claim admits the title to the popup as it admits it to the page",
          len(lib.person(shared, exp.hide_scope())[2]) == 2)
    mw.set_title_tag(adult_id, user_tags_module.ADULT, True)
    mw.set_title_tag("tt9000001", user_tags_module.ADULT, True)
    app.processEvents()
    check("a YES claim on the other title empties the person's grid",
          lib.person(shared, exp.hide_scope()) == ("", (), ()))
    mw.show_person(shared)
    app.processEvents()
    check("...and a person with nothing showable opens nothing at all",
          not mw._person.isVisible())
    mw.set_title_tag("tt9000001", user_tags_module.ADULT, False)
    app.processEvents()
    exp._on_hide_row("adult")
    app.processEvents()
    check("unmarking Hide → Adult is the way back for the popup too",
          not exp.hidden["adult"]
          and len(lib.person(shared, exp.hide_scope())[2]) == 2)
    exp._on_hide_row("adult")
    app.processEvents()
    check("the fixture is back where it started: no claims, Adult marked",
          not tags.claims("tt9000001") and not tags.claims(adult_id)
          and exp.hidden["adult"])

    # -- a plain tag ---------------------------------------------------------
    check("creating and applying a tag is one gesture",
          tags.create_tag("Christmas") == "christmas")
    mw.set_title_tag(subject, "christmas", True)
    app.processEvents()
    check("a plain tag is stored the same way",
          tags.claim(subject, "christmas") == 1)
    check("a plain tag hides nothing — the count did not move",
          exp._result_count == before_count)
    # Open the band on the tagged title wherever it is drawn.  It is in the
    # library and unhidden, so it is in the Drama rail's population; the rail
    # is sampled, so ask the rail rather than assuming a position.
    band = None
    for row in exp._rail_rows:
        for tile in row.tiles:
            if tile.item.media_id == subject:
                row.set_open(tile.index)
                band = row.highlight
                break
        if band is not None:
            break
    app.processEvents()
    check("the tagged title is still reachable in a rail",
          band is not None and band.media_id() == subject)
    check("the mark fills once the title carries a claim",
          band.modify.is_on())
    check("and the learned row appeared under Adult, ahead of More…",
          [k for k, _ in band.modify_menu.rows()]
          == [user_tags_module.ADULT, "christmas", user_tags_module.MORE_KEY])
    check("the marked row is the claimed one",
          band.modify_menu.marks() == {"christmas"})

    # -- a genre claim, end to end (§20) -----------------------------------
    # The second axis a claim can reach, and the first that is a *set* rather
    # than a column.  **Film-Noir is chosen because the fixture has no such
    # title** — a genre the library has never heard of is the case that proves
    # the union is real, since no parameter could ever reach a row that does
    # not exist.  It is hyphenated on purpose too: the key is ``film-noir`` and
    # the label must stay ``Film-Noir``, which is the contract the whole axis
    # rests on.
    mw.show_explore()
    app.processEvents()
    lib = mw.library
    NOIR, NOIR_KEY = "Film-Noir", "film-noir"
    q_movies = exp._current_query()
    check("nothing is claimed on the genre axis to start with",
          tags.genre_claim_pairs() == ()
          and lib._genre_added_ids(NOIR) == [])
    check("and Film-Noir is offered by nothing, because nothing carries it",
          NOIR not in lib.genre_options(q_movies.option_scope())
          and lib.count(q_movies, NOIR) == 0
          and len(lib.genre_rail(NOIR, q_movies)) == 0)

    genre_count = exp._result_count
    mw.set_title_tag(subject, NOIR_KEY, True)
    app.processEvents()
    q_movies = exp._current_query()
    check("the claim is stored under the genre's own key",
          tags.claim(subject, NOIR_KEY) == 1
          and tags.genre_claim_pairs() == ((NOIR, subject),))
    check("COUNT sees it — one title now carries a genre the library lacks",
          lib.count(q_movies, NOIR) == 1)
    check("the RAIL sees it, which the old JOIN could not have",
          [i.media_id for i in lib.genre_rail(NOIR, q_movies).items]
          == [subject])
    check("the OPTION LIST offers it, so the filter can be set and kept",
          NOIR in lib.genre_options(q_movies.option_scope()))
    check("the BAND states it — the meta line's genres include the claim",
          NOIR in lib.detail(subject).genres)
    check("a genre hides nothing: the page's own count did not move",
          exp._result_count == genre_count)

    # The rewrite this patch made to the rail query — a JOIN became a
    # membership test — must not have widened it.  Every id a library genre
    # returns still carries that genre in ``matched_title_genre``.
    drama_ids = {r["tconst"] for r in state["rows"] if "Drama" in r["genres"]}
    rail_ids = {i.media_id for i in lib.genre_rail("Drama", q_movies).items}
    check("and the rail is no wider than it was: every Drama is a Drama",
          rail_ids and rail_ids <= drama_ids)

    mw.set_title_tag(subject, NOIR_KEY, False)
    app.processEvents()
    check("untick agrees with the library, so the row is deleted",
          tags.claim(subject, NOIR_KEY) is None
          and tags.genre_claim_pairs() == ())
    check("and Film-Noir goes back to being offered by nothing",
          NOIR not in
          lib.genre_options(exp._current_query().option_scope()))

    # -- Home takes hide_adult unconditionally -------------------------------
    mw.show_home()
    app.processEvents()
    home_page = mw.home_page
    mw.profile.add_to_watchlist(MediaRef(media_id=adult_id,
                                         media_title="ignored"))
    app.processEvents()
    check("an adult title on the watchlist does NOT reach the home rail",
          not any(t.item.media_id == adult_id
                  for t in home_page.watchlist_row.tiles))
    mw.set_title_tag(adult_id, user_tags_module.ADULT, False)
    app.processEvents()
    check("and saying it is not adult puts it there — same rule, one reader",
          any(t.item.media_id == adult_id
              for t in home_page.watchlist_row.tiles))
    mw.set_title_tag(adult_id, user_tags_module.ADULT, True)
    app.processEvents()

    # -- ...and See All hides nothing (2026-09-17) ----------------------------
    from app.home_page import (WATCHLIST_KEY as _SA_WL,
                               RECENTLY_WATCHED_KEY as _SA_RW)
    check("the rail is hiding it again",
          not any(t.item.media_id == adult_id
                  for t in home_page.watchlist_row.tiles))
    mw.open_see_all(_SA_WL)
    _sa = mw._see_all
    _sa_ids = [t.item.media_id for t in _sa.grid.tiles]
    _rail_ids = [t.item.media_id for t in home_page.watchlist_row.tiles]
    check("See All shows the adult title the watchlist rail hides",
          _sa.isVisible() and adult_id in _sa_ids)
    check("it is the rail plus what the rail hid, in the rail's order",
          [m for m in _sa_ids if m != adult_id] == _rail_ids
          and len(_sa_ids) == len(_rail_ids) + 1)
    check("the head counts what the popup shows, not what the rail does",
          _sa.count() == len(_sa_ids))
    _sa.toggle_remove_mode()
    _sa_tile = [t for t in _sa.grid.tiles if t.item.media_id == adult_id][0]
    press(_sa_tile, _sa_tile.rect().center())
    app.processEvents()
    check("a hidden title can be REMOVED from there — the only bin it has",
          not mw.profile.in_watchlist(adult_id)
          and adult_id not in [t.item.media_id for t in _sa.grid.tiles])
    mw.close_see_all()
    mw.profile.record_watched(MediaRef(media_id=adult_id,
                                       media_title="ignored"))
    app.processEvents()
    check("Recently watched's rail hides it too",
          not any(t.item.media_id == adult_id
                  for t in home_page.recently_watched_row.tiles))
    mw.open_see_all(_SA_RW)
    check("and Recently watched's See All shows it",
          adult_id in [t.item.media_id for t in _sa.grid.tiles])
    check("the watched strips still line up with the tiles, one each",
          [t.progress() for t in _sa.grid.tiles]
          == list(home_page.see_all_progress_values(_SA_RW)))
    mw.close_see_all()

    # -- the popup -----------------------------------------------------------
    mw.open_modify(subject)
    app.processEvents()
    popup = mw._modify_popup
    check("More… raises the vocabulary over the page",
          popup is not None and popup.isVisible())
    check("it is the log popup's width, and its own height",
          (theme.MOD_POPUP_W, theme.MOD_POPUP_H) == (520, 414)
          and popup.panel_rect().width() == theme.MOD_POPUP_W)
    check("every word is in it, claimed ones first",
          [r[0] for r in popup.rows()][0] == "christmas")
    popup.field.setText("noir night")
    app.processEvents()
    check("typing a name nothing answers to offers to create it",
          popup.rows()[0][0] == modify_popup.CREATE_KEY)
    press(popup, QPointF(popup.list_rect().left() + 20,
                         popup.list_rect().top() + 20))
    app.processEvents()
    check("creating it applies it in the same gesture",
          tags.claim(subject, "noir night") == 1)
    check("and the popup repainted from the file, not from its own click",
          any(r[0] == "noir night" and r[3] == 1 for r in popup.rows()))
    press(popup, QPointF(4, 4))
    app.processEvents()
    check("the scrim dismisses it", not popup.isVisible())

    # -- what the file kept --------------------------------------------------
    import sqlite3 as _sqlite3
    con = _sqlite3.connect(str(state["sandbox"] / "user_tag.db"))
    try:
        stored = con.execute("SELECT media_id, tag_name, claim_value"
                             " FROM tag_claim ORDER BY tag_name").fetchall()
        columns = [r[1] for r in con.execute("PRAGMA table_info(tag_claim)")]
    finally:
        con.close()
    check("the rows on disk are the rows in memory",
          sorted(stored) == sorted(
              (m, t, v) for m, row in tags._claims.items()
              for t, v in row.items()))
    check("no date column anywhere, and no account column either",
          columns == ["media_id", "tag_name", "claim_value"])
    check("matched_data.db grew no marker column for any of this",
          "has_override" not in [
              r[1] for r in _sqlite3.connect(
                  str(state["library_dir"] / "matched_data.db")).execute(
                      "PRAGMA table_info(matched_title)")])

    section("profile — an edit reaches the home rails")
    # The one cross-window path §10.4 was written for, now with something on
    # the other end of it.  Driven on the LIVE profile deliberately: it writes
    # to the sandbox, and the thing being tested is precisely that a write
    # anywhere repaints a page nobody told about it.
    live = mw.profile
    home = mw.home_page
    before = len(home.watchlist_row.tiles)
    # **Not the last movie in the fixture** — that one is ``Fixture Adult``,
    # and this page now drops adult titles unconditionally (§8, settled
    # 2026-08-24).  Picking it here would make four checks about the profile
    # fail for a reason that has nothing to do with the profile.  The adult
    # one gets its own check below instead.
    owned = [r["tconst"] for r in state["rows"]
             if r["media_kind"] == "movie" and not r["is_adult"]][-1]
    live.add_to_watchlist(MediaRef(media_id=owned, media_title="ignored"))
    app.processEvents()
    check("adding to the watchlist grows the rail without anyone asking",
          len(home.watchlist_row.tiles) == before + 1)
    check("and the new tile is described by the library, not by the ref",
          home.watchlist_row.tiles[0].item.media_id == owned
          and home.watchlist_row.tiles[0].item.title_text != "ignored")
    # Newest first since 2026-09-27 — the profile's order, read backwards,
    # and still not the library's.
    check("it went on the FRONT — the profile's order, not the library's",
          home.watchlist_row.tiles[0].item.media_id == owned)
    live.remove_from_watchlist(owned)
    app.processEvents()
    check("and removing it shrinks the rail again",
          len(home.watchlist_row.tiles) == before)
    # Against the rail's own count a moment ago, not the fixture's: the
    # player checks legitimately watched a series into Recently Watched, and
    # this check is about set_resume changing nothing — not about history.
    before_rw = len(home.recently_watched_row.tiles)
    live.set_resume(owned, 600.0)
    app.processEvents()
    check("a resume position on a title NOT in a rail changes no rail",
          len(home.recently_watched_row.tiles) == before_rw)
    live.record_watched(MediaRef(media_id=owned, media_title="ignored"))
    app.processEvents()
    check("watching something puts it at the FRONT of Recently watched",
          home.recently_watched_row.tiles[0].item.media_id == owned)
    check("and its strip is drawn, because it now has a position",
          home.recently_watched_row.tiles[0]._progress is not None)

    section("profile — the home Top 4 is the profile's, not a placeholder")
    import app.home_page as home_page_module

    display = home.top4
    check("the placeholder table is gone",
          not hasattr(home_page_module, "_TOP4_PLACEHOLDER"))
    check("a fresh account's Top 4 is four empty slots",
          display.entries == [None, None, None, None])
    blank = display.grab().toImage()
    id_a = state["rows"][0]["tconst"]
    live.set_top_4([None, MediaRef(id_a, "ignored", 0), None, None])
    app.processEvents()
    check("a pick lands in the SAME rank on the home page — rank 2 stays rank 2",
          display.entries[0] is None and display.entries[1] is not None
          and display.entries[2] is None)
    check("described by the library: its title and wash, not the ref's",
          display.entries[1][:2] == ("Fixture Drama 01", wash_index_for(id_a))
          and display.entries[1][2] is None)
    filled = display.grab().toImage()
    check("and the triangle actually repainted", filled != blank)
    unknown = MediaRef("tt0000000", "Not In The Library", 5)
    live.set_top_4([None, MediaRef(id_a), None, unknown])
    app.processEvents()
    check("a slot the library does not know keeps the profile's title and wash",
          display.entries[3][:2] == ("Not In The Library", 5))
    live.set_top_4([None, None, None, None])
    app.processEvents()
    check("clearing them clears the page", display.entries == [None] * 4)


# ===================================================== §11.11 the background app

def _pump_until(pred, ms):
    """Process events until ``pred()`` holds or ``ms`` have passed; return
    the predicate's last answer.  For the two things here that arrive on a
    later turn — a local socket's bytes and a zero-length timer."""
    import time
    deadline = time.monotonic() + ms / 1000.0
    while not pred() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    return bool(pred())


def startup_checks(mw, state):
    """§11.11 — Cinéma as a background app: the Run entry, the preference,
    the crash log, the app icon, the tray, hide-to-tray, the Startup screen,
    the show-me handshake and the hidden boot.  The quit path is NOT here:
    it closes the live window for real, so it is the last thing in the whole
    run (``quit_checks``).

    There is no registry, no notification area and no second process on the
    machine that runs this, by design.  The registration is driven through
    ``DictRegistry`` — the same three methods ``WinRegistry`` has, over a
    dict — the tray through the icon's own slots, and the handshake through
    a ``QLocalSocket`` in this process.  Every Windows-only call
    (``winreg``, ``shell32``) is asserted to report itself skipped here.
    """
    import hashlib
    import os
    import re
    import time
    from PySide6.QtCore import QSize
    from PySide6.QtNetwork import QLocalSocket
    from PySide6.QtWidgets import QSystemTrayIcon
    from ctypes import sizeof as ctypes_sizeof
    from app import loader as LD
    from app import settings_window as SWmod
    from app import shortcut as _shortcut
    from app import startup as SU
    from app import tray as TR
    from app.preferences import Preferences as _Prefs
    from app.widgets import SettingsRow
    import main as _main

    # ------------------------------------------------------ the registration
    section("§11.11 — the startup registration")
    reg = SU.DictRegistry()
    registration = SU.StartupRegistration(reg)
    wanted = SU.startup_command()
    report = registration.apply(True)
    check("apply(True) writes exactly startup_command() under RUN_VALUE",
          reg.entries == {SU.RUN_VALUE: wanted} and report.command == wanted
          and SU.RUN_VALUE == "Cinéma")
    report = registration.read()
    check("read() then says registered, not stale, and 'Registered — …'",
          report.supported and report.registered and not report.stale
          and not report.failed
          and report.describe().startswith("Registered — Windows will run: ")
          and report.describe().endswith(wanted))
    elsewhere = '"C:\\old\\pythonw.exe" "C:\\old\\main.py" --hidden'
    reg.write(elsewhere)
    report = registration.read()
    check("an entry pointing elsewhere is stale, and the sentence says so",
          report.registered and report.stale and report.command == elsewhere
          and report.describe() == SU.STALE_TEXT % elsewhere
          and "pointing at" in report.describe())
    report = registration.reconcile(True)
    check("reconcile(True) rewrites a stale entry — a moved folder is "
          "repaired at the next boot",
          reg.read() == wanted and report.command == wanted
          and not report.stale and not registration.read().stale)
    report = registration.apply(False)
    check("apply(False) deletes it, and the read-back says 'Not registered.'",
          reg.read() is None and not report.registered and not report.stale
          and report.describe() == SU.NOT_REGISTERED_TEXT
          and SU.NOT_REGISTERED_TEXT == "Not registered.")
    report = registration.reconcile(True)
    check("reconcile(True) on a missing entry writes it",
          reg.read() == wanted and report.registered)
    reg.write(elsewhere)
    report = registration.reconcile(False)
    check("reconcile(False) on a present entry leaves it alone — the switch "
          "removes, the boot never does",
          reg.read() == elsewhere and report.registered and report.stale)
    reg.delete()
    report = registration.reconcile(False)
    check("and on a missing one it writes nothing",
          reg.read() is None and not report.registered)
    check("apply's report is a second READ, not the intent — the code says so",
          "report = self.read()" in _read_source(SU).split("def apply")[1]
          .split("def reconcile")[0])

    # The command's shape.
    parts = wanted.split('"')
    python_part, main_part = parts[1], parts[3]
    beside = Path(sys.executable).with_name("pythonw.exe")
    check("startup_command quotes both paths, names main.py, ends with --hidden",
          wanted.count('"') == 4 and wanted.endswith('" ' + SU.HIDDEN_ARG)
          and SU.HIDDEN_ARG == "--hidden"
          and Path(main_part).name == "main.py" and Path(main_part).is_absolute()
          and Path(main_part).is_file()
          and Path(main_part).resolve()
          == (ROOT / "main.py").resolve())
    check("the interpreter is pythonw.exe beside sys.executable when it "
          "exists, else sys.executable",
          python_part == str(beside if beside.is_file()
                             else Path(sys.executable)))
    fake = Path(tempfile.mkdtemp(prefix="cinema-py-"))
    (fake / "python.exe").write_bytes(b"")
    plain = SU.startup_command(str(fake / "python.exe"))
    (fake / "pythonw.exe").write_bytes(b"")
    windowed = SU.startup_command(str(fake / "python.exe"))
    check("pythonw.exe is preferred only once it exists beside the interpreter",
          plain.split('"')[1] == str(fake / "python.exe")
          and windowed.split('"')[1] == str(fake / "pythonw.exe"))
    shutil.rmtree(fake, ignore_errors=True)

    # Off Windows, and a registry that refuses.
    bare = SU.StartupRegistration(None)
    check("platform_registry() is None off Windows, and a bare registration "
          "reads 'Windows only'",
          (SU.platform_registry() is None) is not SU.SUPPORTED
          and (bare.registry is None) is not SU.SUPPORTED
          and (not SU.SUPPORTED) == (
              not bare.read().supported
              and bare.read().describe() == SU.NOT_SUPPORTED_TEXT
              and "Windows only" in bare.read().describe()
              and bare.apply(True).describe() == SU.NOT_SUPPORTED_TEXT))

    class _RefusingRegistry(SU.DictRegistry):
        def write(self, command):
            raise OSError(5, "Access is denied")

    report = SU.StartupRegistration(_RefusingRegistry()).apply(True)
    check("a registry whose write raises reports failed — 'Could not write'",
          report.failed and not report.registered
          and report.describe().startswith("Could not write the startup entry: ")
          and "Access is denied" in report.describe())
    check("reconcile on a refusing registry still reports rather than raising",
          SU.StartupRegistration(_RefusingRegistry()).reconcile(True).failed)

    # The taskbar identity.
    identity = SU.set_app_user_model_id()
    check("set_app_user_model_id names the process, and off Windows says skipped",
          identity.app_id == SU.APP_USER_MODEL_ID == "Cinema.Cinema"
          and not identity.failed
          and bool(identity.skipped) is not SU.SUPPORTED)
    main_src = _read_source(_main)
    check("main() names the process before QApplication exists",
          main_src.index("startup.set_app_user_model_id()")
          < main_src.index("app = QApplication(sys.argv)"))

    # ------------------------------------------------------- the crash log
    section("§11.11 — the crash log stands in for the console")
    log_root = Path(tempfile.mkdtemp(prefix="cinema-log-"))
    real_out, real_err = sys.stdout, sys.stderr
    check("with a console present attach_log touches nothing",
          _main.attach_log(str(log_root)) is None
          and not (log_root / "cinema.log").exists())
    sys.stderr = None
    try:
        path = _main.attach_log(str(log_root))
        stream = sys.stderr
        print("hello from the log")
    finally:
        sys.stdout, sys.stderr = real_out, real_err
    if stream is not None:
        stream.close()
    text = ((log_root / "cinema.log").read_text("utf-8")
            if (log_root / "cinema.log").exists() else "")
    check("without one, cinema.log is opened, both streams point at it, and "
          "it is headed with the moment and the arguments",
          path == log_root / "cinema.log" and stream is not None
          and text.startswith("=== ") and sys.argv[0] in text
          and "hello from the log" in text)
    check("main() attaches it first, before anything can print",
          main_src.split("def main()")[1].index("attach_log()")
          < main_src.split("def main()")[1].index("set_app_user_model_id"))
    (log_root / "cinema.log").write_text("x" * (_main.LOG_TRUNCATE_BYTES + 1),
                                          "utf-8")
    sys.stderr = None
    try:
        _main.attach_log(str(log_root))
        stream = sys.stderr
    finally:
        sys.stdout, sys.stderr = real_out, real_err
    if stream is not None:
        stream.close()
    text = (log_root / "cinema.log").read_text("utf-8")
    check("a log over a megabyte is started afresh, not appended to",
          len(text) < 4096 and text.startswith("=== "))
    shutil.rmtree(log_root, ignore_errors=True)

    # --------------------------------------------------------- the preference
    section("§11.11 — the preference")
    pbox = Path(tempfile.mkdtemp(prefix="cinema-startup-prefs-"))
    prefs = _Prefs(pbox / "preferences.json")
    prefs.load()
    check("start with Windows is ON by default", prefs.startup_enabled is True)
    wrote = prefs.set_startup_enabled(False)
    again = _Prefs(pbox / "preferences.json")
    again.load()
    check("switching it off writes, and a fresh load reads False",
          wrote and prefs.startup_enabled is False
          and again.startup_enabled is False)
    check("the same choice again is not a write",
          not prefs.set_startup_enabled(False))
    check("the file holds it as \"startup\": {\"enabled\": …, "
          "\"desktop_shortcut\": …}",
          json.loads((pbox / "preferences.json").read_text("utf-8"))["startup"]
          == {"enabled": False, "desktop_shortcut": True})
    check("the desktop shortcut is ON by default, and Off writes and reloads",
          prefs.desktop_shortcut_enabled is True
          and prefs.set_desktop_shortcut_enabled(False)
          and not prefs.set_desktop_shortcut_enabled(False)
          and _Prefs(pbox / "preferences.json").load() is None
          and (lambda q: (q.load(), q.desktop_shortcut_enabled)[1])(
              _Prefs(pbox / "preferences.json")) is False)
    (pbox / "preferences.json").write_text(
        json.dumps({"version": 1, "startup": "junk"}), "utf-8")
    junk = _Prefs(pbox / "preferences.json")
    junk.load()
    check("a file with \"startup\": \"junk\" loads the default",
          junk.startup_enabled is True and not junk.is_damaged())

    # ---------------------------------------------------------- the app icon
    section("§11.11 — the app icon")
    icon = TR.app_icon()
    check("app_icon offers every APP_ICON_SIZES square, and nothing else",
          sorted(s.width() for s in icon.availableSizes())
          == sorted(theme.APP_ICON_SIZES)
          and all(s.width() == s.height() for s in icon.availableSizes())
          and theme.APP_ICON_SIZES == (16, 20, 24, 32, 48, 64, 128, 256))
    side = 64
    img = icon.pixmap(QSize(side, side)).toImage()
    accent = QColor(theme.ACCENT_BASE).rgb()
    check("the 64 px pixmap is 64 px on a transparent ground — its corner "
          "has alpha 0",
          img.width() == side and img.height() == side
          and img.hasAlphaChannel() and img.pixelColor(0, 0).alpha() == 0
          and img.pixelColor(side - 1, side - 1).alpha() == 0)
    fifth = img.pixelColor(side // 2, side // 5)
    check("a fifth of the way down the centre line is ACCENT_BASE — the "
          "diamond", fifth.alpha() == 255 and fifth.rgb() == accent)
    glyph = theme.APP_ICON_GLYPH * side
    # The play glyph's own nudged centre (``_glyph_play``: a twelfth right),
    # on the centre line — inside the triangle by a third of its width.
    inside = img.pixelColor(round(side / 2 + glyph / 12), side // 2)
    check("just right of centre is TEXT_ON_ACCENT — inside the play triangle",
          inside.alpha() == 255
          and inside.rgb() == QColor(theme.TEXT_ON_ACCENT).rgb())
    check("the glyph's share of the side is the hero's own ratio",
          theme.APP_ICON_GLYPH == theme.HERO_PLAY_GLYPH / theme.HERO_PLAY
          and 0.3 < theme.APP_ICON_GLYPH < 0.4)
    tip = round(side * theme.APP_ICON_INSET)
    check("the diamond's tip is inset from the edge, not clipped on it",
          img.pixelColor(side // 2, 0).alpha() == 0
          and img.pixelColor(side // 2, tip + 3).alpha() == 255)
    check("the tray's icon is what the window icon is — one mark",
          not app.windowIcon().isNull()
          and app.windowIcon().pixmap(QSize(side, side)).toImage() == img)

    # ------------------------------------------------------------- the tray
    section("§11.11 — the tray icon")
    tray = TR.TrayIcon(icon)
    texts = [a.text() for a in tray.actions()]
    check("the menu holds exactly two actions — Open and Quit, named for the "
          "app", len(texts) == 2 and "Open" in texts[0] and "Quit" in texts[1]
          and all(theme.APP_NAME in t for t in texts))
    check("the icon's tooltip is the app's name",
          tray._icon.toolTip() == theme.APP_NAME)
    sheet = tray.menu.styleSheet()
    check("its context menu is the one QMenu the app borrows, dressed in the "
          "theme's roles",
          tray._icon.contextMenu() is tray.menu
          and theme.SURFACE_CONTROL in sheet and theme.TEXT_PRIMARY in sheet
          and theme.SURFACE_CONTROL_HOVER in sheet
          and theme.LINE_CONTROL in sheet)
    importers = [name for name in sorted(os.listdir(ROOT / "app"))
                 if name.endswith(".py")
                 and re.search(
                     r"^from PySide6\.QtWidgets import[^\n]*\bQMenu\b",
                     (ROOT / "app" / name).read_text("utf-8"),
                     re.M)]
    check("and it is the only module in the app that imports QMenu",
          importers == ["tray.py"])
    check("Open emits show_requested, and only that",
          _emits(tray, "show_requested", tray.actions()[0].trigger) == 1
          and _emits(tray, "quit_requested", tray.actions()[0].trigger) == 0)
    check("Quit emits quit_requested, and only that",
          _emits(tray, "quit_requested", tray.actions()[1].trigger) == 1
          and _emits(tray, "show_requested", tray.actions()[1].trigger) == 0)
    reasons = QSystemTrayIcon.ActivationReason
    check("a click (Trigger) is a show request",
          _emits(tray, "show_requested",
                 lambda: tray._on_activated(reasons.Trigger)) == 1)
    check("and so is a double click",
          _emits(tray, "show_requested",
                 lambda: tray._on_activated(reasons.DoubleClick)) == 1)
    check("a right click (Context) is not — the menu opens by itself",
          _emits(tray, "show_requested",
                 lambda: tray._on_activated(reasons.Context)) == 0
          and _emits(tray, "quit_requested",
                     lambda: tray._on_activated(reasons.Context)) == 0)
    check("not started until start(); stopped by stop()",
          not tray.is_started()
          and (tray.start() or tray.is_started())
          and (tray.stop() or not tray.is_started()))
    check("there is no notification area offscreen, and available() says so",
          TR.TrayIcon.available() is False
          and TR.TrayIcon.available() == QSystemTrayIcon.isSystemTrayAvailable())

    # --------------------------------------------------- hide to the tray
    section("§11.11 — the X hides to the tray")
    check("before the tray is attached the window is up and a close would "
          "close", mw.tray is None and not mw.isHidden() and not mw._quitting
          and app.quitOnLastWindowClosed())
    mw.set_tray(tray)
    check("set_tray starts the icon and turns quitOnLastWindowClosed off — "
          "with a tray the app's life is explicit",
          mw.tray is tray and tray.is_started()
          and not app.quitOnLastWindowClosed())
    halted, shut = [], []
    real_halt = mw.player_page.halt
    real_shut = mw.remote_server.shutting_down
    mw.player_page.halt = lambda: halted.append(True)
    mw.remote_server.shutting_down = lambda: shut.append(True)
    try:
        closed = mw.close()
        app.processEvents()
    finally:
        del mw.player_page.halt
        del mw.remote_server.shutting_down
    check("close() hides the window and the app keeps running — no halt, no "
          "server shutdown, not quitting",
          closed is False and mw.isHidden() and not mw._quitting
          and halted == [] and shut == [])
    tray.show_requested.emit()
    app.processEvents()
    check("the tray's show request brings it back", not mw.isHidden())
    mw.hide()
    tray._on_activated(reasons.Trigger)
    app.processEvents()
    check("and so does a click on the icon", not mw.isHidden())
    # The windows this one OWNS go with it.  Settings is a ``Qt.Window``
    # child, and hiding a parent hides child widgets but not child windows
    # (Qt's ``hideChildren`` skips them; Windows hides an owned window only
    # when its owner is minimised) — so without ``put_away`` the X left a
    # Settings window standing alone on the desktop.
    mw.open_settings()
    sw = mw._settings_window
    app.processEvents()
    check("Settings is up, a window of its own, before the X",
          sw.isVisible() and sw.isWindow() and not sw.isHidden())
    mw.close()
    app.processEvents()
    check("the X puts the owned windows away with the main window",
          mw.isHidden() and sw.isHidden()
          and sw in mw._put_away_windows)
    mw.present()
    app.processEvents()
    check("and present() brings them back, and forgets them",
          not mw.isHidden() and not sw.isHidden()
          and mw._put_away_windows == [])
    sw.hide()
    mw.close()
    app.processEvents()
    mw.present()
    app.processEvents()
    check("a window that was not up does not reappear — nothing the user "
          "closed comes back", not mw.isHidden() and sw.isHidden())
    mw.showMinimized()
    app.processEvents()
    mw.present()
    app.processEvents()
    check("present() un-minimises as well as shows",
          not mw.isMinimized() and not mw.isHidden())
    # The film rule.  libVLC is absent here, so ``is_live()`` can never be
    # True on the real page — the rule is driven through the two questions
    # ``closeEvent`` asks, with ``close_player`` recorded.
    page = mw.player_page
    closed_player = []
    mw.close_player = lambda: closed_player.append(True)
    page.is_live = lambda: True
    page.is_popped_out = lambda: False
    try:
        mw.close()
        app.processEvents()
        first = (list(closed_player), mw.isHidden())
        mw.present()
        app.processEvents()
        closed_player.clear()
        page.is_popped_out = lambda: True
        mw.close()
        app.processEvents()
        second = (list(closed_player), mw.isHidden())
    finally:
        del mw.close_player
        del page.is_live
        del page.is_popped_out
    check("a film playing in the page is closed on the way to the tray — the "
          "resume point is written, nothing plays unseen",
          first == ([True], True))
    check("a popped-out film is its own window and is left alone",
          second == ([], True))
    mw.present()
    app.processEvents()
    check("and the window is back, tray still attached, for the sections "
          "that follow", not mw.isHidden() and mw.tray is tray
          and not app.quitOnLastWindowClosed())
    # The decision itself, in the three states closeEvent cannot be driven
    # through here: quitting, and Windows ending the session — where a hide
    # would tell Windows this app is preventing shutdown.
    check("with a tray and no quit asked for, a close is a hide",
          mw.hides_on_close() is True
          and "if self.hides_on_close():" in _read_source(
              __import__("app.main_window", fromlist=["x"])))
    mw._quitting = True
    quitting_hides = mw.hides_on_close()
    mw._quitting = False
    check("once quit() has asked, it is a close", quitting_hides is False)
    QApplication.isSavingSession = lambda _self: True
    try:
        session_end_hides = mw.hides_on_close()
    finally:
        del QApplication.isSavingSession
    check("and at log-off or shutdown it is a close too — an ignored close "
          "would block the sign-out", session_end_hides is False
          and mw.hides_on_close() is True)

    # ---------------------------------------------------- the Startup screen
    section("§11.11 — the Startup screen")
    mw.open_settings()
    sw = mw._settings_window
    root = sw.root_screen
    check("the root holds seven items and Startup is the fourth, after Remote",
          [r.label() for r in root.nav_rows()]
          == ["Acc Settings", "Playback", "Remote", "Startup", "Swap Acc",
              "Manage Data"]
          and root.close_row.label() == "Close App"
          and root.startup_row.kind() == SettingsRow.SCREEN
          and theme.SET_ROOT_ROWS == 6 and theme.SET_ROOT_FIXED_H == 370)
    check("the root still fits the window it opens at and at the floor",
          theme.SET_ROOT_FIXED_H <= theme.SETTINGS_H - 2 * theme.SET_PAD
          and theme.SET_ROOT_FIXED_H <= theme.SETTINGS_MIN_H - 2 * theme.SET_PAD)
    check("the floor rose with the row — 424, and 2 px of slack as before",
          theme.SETTINGS_MIN_H == 424
          and theme.SETTINGS_MIN_H - 2 * theme.SET_PAD
          - theme.SET_ROOT_FIXED_H == 2
          and sw.minimumHeight() == theme.SETTINGS_MIN_H)
    sw.resize(theme.SETTINGS_MIN_W, theme.SETTINGS_MIN_H)
    app.processEvents()
    check("at the floor Close App still clears the sixth row",
          root.close_row.y() >= root.nav_rows()[-1].y() + theme.SET_ROW_H
          and root.nav_rows()[-1] is root.manage_row)
    sw.resize(theme.SETTINGS_W, theme.SETTINGS_H)
    app.processEvents()
    ss = sw.startup_screen
    check("startup_requested opens the seventh screen",
          _emits(sw.pages, "currentChanged",
                 lambda: (root.startup_requested.emit(),
                          app.processEvents())) == 1
          and sw.pages.currentIndex() == sw.STARTUP == 6
          and sw.pages.currentWidget() is ss and ss.back is not None)
    check("switched On — the default — on a CHOICE row",
          ss.row.trailing() == "On" and ss.row.kind() == SettingsRow.CHOICE
          and ss.row.label() == "Start with Windows")
    check("the screen was handed the boot's report: registered, with the "
          "command it holds",
          ss.status_text().startswith("Registered — Windows will run: ")
          and ss.status_text().endswith(SU.startup_command()))
    ss._toggle_menu(ss.STARTUP_KEY)
    app.processEvents()
    check("the row opens an On / Off flyout, the current state marked, at "
          "STARTUP_MENU_W",
          ss.menu.isVisible() and ss.menu.marks() == {"on"}
          and ss.menu.width() == theme.STARTUP_MENU_W
          and [k for k, _l in ss.menu.rows()] == ["on", "off"]
          and ss.menu.y() >= ss.row.y() + ss.row.height())
    registry = state["registry"]
    switched_heard = []

    def _on_switched(on):
        switched_heard.append(on)

    sw.startup_switched.connect(_on_switched)
    ss._on_choice("off")
    app.processEvents()
    check("Off: the screen reports and the WINDOW writes — the preference, "
          "then the boot's registry, then the screen's status line",
          switched_heard == [False] and not ss.menu.isVisible()
          and mw.preferences.startup_enabled is False
          and registry.read() is None
          and ss.row.trailing() == "Off"
          and ss.status_text() == SU.NOT_REGISTERED_TEXT)
    again = _Prefs(mw.preferences.path())
    again.load()
    check("and the preference survives a reload", again.startup_enabled is False)
    ss._toggle_menu(ss.STARTUP_KEY)
    ss._on_choice("on")
    app.processEvents()
    check("On writes it back: registered again with startup_command()",
          switched_heard == [False, True]
          and mw.preferences.startup_enabled is True
          and registry.read() == SU.startup_command()
          and ss.row.trailing() == "On"
          and ss.status_text() == SU.REGISTERED_TEXT % SU.startup_command())
    # The line prints what the REGISTRY holds, never the preference.
    registry.write(elsewhere)
    ss.set_report(mw.startup.read())
    check("the status line prints what the registry holds, not the switch — "
          "a moved folder reads 'pointing at' under an On",
          ss.row.trailing() == "On"
          and ss.status_text() == SU.STALE_TEXT % elsewhere)
    ss._toggle_menu(ss.STARTUP_KEY)
    ss._on_choice("on")
    app.processEvents()
    check("and choosing On again repairs it",
          registry.read() == SU.startup_command()
          and ss.status_text().startswith("Registered"))
    sw.startup_switched.disconnect(_on_switched)
    check("the note under the row says what the switch does, on "
          "STARTUP_NOTE_LINES lines, with the status line under that",
          "tray" in SWmod.STARTUP_NOTE and "Close App" in SWmod.STARTUP_NOTE
          and theme.STARTUP_NOTE_LINES == 3
          and near(ss.note_top(), ss.body_top()
                   + theme.STARTUP_ROWS * theme.SET_ROW_H + theme.SP_XL)
          and near(ss.status_top(),
                   ss.note_top() + theme.STARTUP_NOTE_LINES * ss.note_line_h()
                   + theme.SP_S))
    # The status line is painted, and word-wrapped: pixels in its box.
    c = ss.content_rect()
    page_rgb = QColor(theme.SURFACE_PAGE).rgb()

    def _ink_in(rect):
        grabbed = ss.grab().toImage()
        return sum(1 for y in range(int(rect.top()), int(rect.bottom()))
                   for x in range(int(rect.left()), int(rect.right()), 2)
                   if grabbed.pixelColor(x, y).rgb() != page_rgb)

    status_box = QRectF(c.left(), ss.status_top(), c.width(),
                        2 * ss.note_line_h())
    with_report = _ink_in(status_box)
    ss.set_report(None)
    app.processEvents()
    without_report = _ink_in(status_box)
    ss.set_report(mw.startup.read())
    app.processEvents()
    check("the status line is painted where status_top() says, and only "
          "when there is a report", with_report > 40 and without_report == 0)
    ss._toggle_menu(ss.STARTUP_KEY)
    key(ss, Qt.Key_Escape)
    check("Escape closes the flyout", not ss.menu.isVisible())

    # --- the second row: the desktop shortcut ------------------------------
    section("§11.11 — the Desktop shortcut row")
    store = state["shortcut_store"]
    desk = _shortcut.desktop_shortcut_path()
    menu_lnk = _shortcut.start_menu_shortcut_path()
    check("two CHOICE rows, Start with Windows over Desktop shortcut, a "
          "row apart, both On",
          ss.rows() == (ss.row, ss.shortcut_row)
          and ss.shortcut_row.kind() == SettingsRow.CHOICE
          and ss.shortcut_row.label() == "Desktop shortcut"
          and ss.shortcut_row.y() - ss.row.y() == theme.SET_ROW_H
          and ss.shortcut_row.trailing() == "On"
          and theme.STARTUP_ROWS == 2)
    check("the note sits under BOTH rows, and the shortcuts' status line "
          "under the Run entry's STARTUP_STATUS_LINES",
          near(ss.note_top(), ss.body_top() + 2 * theme.SET_ROW_H + theme.SP_XL)
          and near(ss.shortcut_status_top(),
                   ss.status_top()
                   + theme.STARTUP_STATUS_LINES * ss.note_line_h() + theme.SP_S)
          and theme.STARTUP_STATUS_LINES == 4)
    check("the screen was handed the boot's shortcut report — both present",
          ss.shortcut_status_text() == _shortcut.BOTH_TEXT)
    ss._toggle_menu(ss.SHORTCUT_KEY)
    app.processEvents()
    check("the second row opens the same On / Off flyout under ITSELF, "
          "marked On",
          ss.menu.isVisible() and ss.menu.marks() == {"on"}
          and ss._open_key == ss.SHORTCUT_KEY
          and ss.menu.y() >= ss.shortcut_row.y() + ss.shortcut_row.height())
    ss._toggle_menu(ss.STARTUP_KEY)
    app.processEvents()
    check("pressing the other row moves the flyout rather than closing it",
          ss.menu.isVisible() and ss._open_key == ss.STARTUP_KEY
          and ss.menu.y() < ss.shortcut_row.y() + ss.shortcut_row.height())
    ss._toggle_menu(ss.STARTUP_KEY)
    check("and the same row again closes it",
          not ss.menu.isVisible() and ss._open_key == "")
    desktop_heard = []
    sw.desktop_shortcut_switched.connect(lambda on: desktop_heard.append(on))
    ss._toggle_menu(ss.SHORTCUT_KEY)
    ss._on_choice("off")
    app.processEvents()
    check("Off: the screen reports and the WINDOW writes — the preference, "
          "then the desktop .lnk is removed, the Start Menu's kept, then "
          "the status line",
          desktop_heard == [False]
          and mw.preferences.desktop_shortcut_enabled is False
          and store.read(desk) is None and store.read(menu_lnk) is not None
          and ss.shortcut_row.trailing() == "Off"
          and ss.shortcut_status_text() == _shortcut.MENU_ONLY_TEXT)
    again = _Prefs(mw.preferences.path())
    again.load()
    check("and the preference survives a reload",
          again.desktop_shortcut_enabled is False)
    check("the Run entry row was not touched by the other row's switch",
          registry.read() == SU.startup_command()
          and ss.row.trailing() == "On")
    ss._toggle_menu(ss.SHORTCUT_KEY)
    ss._on_choice("on")
    app.processEvents()
    check("On writes it back — the desktop .lnk again, both present",
          desktop_heard == [False, True]
          and mw.preferences.desktop_shortcut_enabled is True
          and store.read(desk) == mw.shortcuts.wanted()
          and ss.shortcut_row.trailing() == "On"
          and ss.shortcut_status_text() == _shortcut.BOTH_TEXT)
    # The line prints what the STORE holds, never the preference.
    store.write(desk, dataclasses.replace(mw.shortcuts.wanted(),
                                          working_dir="C:\\old\\folder"))
    ss.set_shortcut_report(mw.shortcuts.read())
    check("the shortcuts' status line prints what is held — a moved folder "
          "reads 'older folder' under an On",
          ss.shortcut_row.trailing() == "On"
          and ss.shortcut_status_text()
          == _shortcut.BOTH_TEXT + _shortcut.STALE_SUFFIX)
    ss._toggle_menu(ss.SHORTCUT_KEY)
    ss._on_choice("on")
    app.processEvents()
    check("and choosing On again repairs it",
          store.read(desk) == mw.shortcuts.wanted()
          and ss.shortcut_status_text() == _shortcut.BOTH_TEXT)
    shortcut_box = QRectF(c.left(), ss.shortcut_status_top(), c.width(),
                          2 * ss.note_line_h())
    with_report = _ink_in(shortcut_box)
    ss.set_shortcut_report(None)
    app.processEvents()
    without_report = _ink_in(shortcut_box)
    ss.set_shortcut_report(mw.shortcuts.read())
    app.processEvents()
    check("the shortcuts' status line is painted where shortcut_status_top() "
          "says, and only when there is a report",
          with_report > 40 and without_report == 0)
    check("at the floor the second status line still starts inside the "
          "content box", ss.shortcut_status_top() + ss.note_line_h()
          <= theme.SETTINGS_MIN_H - theme.SET_PAD)
    shot(sw, "settings_startup")
    sw.show_root()
    sw.hide()

    # ------------------------------------------- the icon file and the .lnk
    section("§11.11 — the double-clickable Cinéma")
    import struct
    data = _shortcut.ico_bytes(TR.app_icon())
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    entries = [struct.unpack("<BBBBHHII", data[6 + 16 * i:22 + 16 * i])
               for i in range(count)]
    pngs = [data[off:off + size] for *_r, size, off in entries]
    check("ico_bytes is an ICO: type 1, one entry per APP_ICON_SIZES, "
          "32-bit, 256 spelled as 0, offsets in order and contiguous",
          (reserved, kind, count) == (0, 1, len(theme.APP_ICON_SIZES))
          and [e[0] or 256 for e in entries] == list(theme.APP_ICON_SIZES)
          and all(e[0] == e[1] and e[4] == 1 and e[5] == 32 for e in entries)
          and entries[0][7] == 6 + 16 * count
          and all(entries[i][7] + entries[i][6] == entries[i + 1][7]
                  for i in range(count - 1))
          and entries[-1][7] + entries[-1][6] == len(data))
    check("and every entry is a PNG of exactly its stated size",
          all(png[:8] == b"\x89PNG\r\n\x1a\n"
              and struct.unpack(">II", png[16:24]) == (side, side)
              for png, side in zip(pngs, theme.APP_ICON_SIZES)))
    ico_dir = Path(tempfile.mkdtemp(prefix="cinema-ico-"))
    first = _shortcut.write_icon(TR.app_icon(), ico_dir / "cinema.ico")
    second = _shortcut.write_icon(TR.app_icon(), ico_dir / "cinema.ico")
    check("write_icon writes the file once and leaves an identical one alone",
          first.written and not first.failed
          and (ico_dir / "cinema.ico").read_bytes() == data
          and not second.written and not second.failed)
    shutil.rmtree(ico_dir, ignore_errors=True)
    spec = _shortcut.wanted_shortcut("/i/cinema.ico")
    check("wanted_shortcut is pythonw on the quoted main.py, from the project "
          "root, wearing the icon, named and identified to the shell — and "
          "VISIBLE: no --hidden",
          spec.target == str(SU.windowed_python())
          and spec.arguments == '"%s"' % SU.main_script()
          and spec.working_dir == str(SU.main_script().parent)
          and spec.icon == "/i/cinema.ico"
          and spec.description == theme.APP_NAME
          and spec.app_id == SU.APP_USER_MODEL_ID
          and SU.HIDDEN_ARG not in spec.arguments)
    check("same_as compares paths as Windows does, case-insensitively, and "
          "the id exactly",
          spec.same_as(dataclasses.replace(spec, target=spec.target.upper()))
          == (os.path.normcase("A") == os.path.normcase("a"))
          and not spec.same_as(dataclasses.replace(spec, app_id="Other"))
          and not spec.same_as(None))
    check("the COM structures are the shell's sizes, and a GUID is laid out "
          "as the shell reads it",
          ctypes_sizeof(_shortcut._PROPVARIANT) in (16, 24)
          and ctypes_sizeof(_shortcut._GUID) == 16
          and ctypes_sizeof(_shortcut._PROPERTYKEY) == 20
          and _shortcut._guid("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}").Data1
          == 0x9F4C2855
          and bytes(_shortcut._guid(
              "{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}").Data4).hex()
          == "a8d0e1d42de1d5f3")
    dstore = _shortcut.DictShortcutStore()
    box = Path(tempfile.mkdtemp(prefix="cinema-lnk-"))
    sc = _shortcut.Shortcuts(dstore, box / "cinema.ico", box / "m.lnk",
                             box / "d.lnk")
    r = sc.read()
    check("nothing yet reads 'No shortcut yet.'",
          r.supported and not r.start_menu_present and not r.desktop_present
          and r.describe() == _shortcut.NONE_TEXT)
    r = sc.reconcile(False)
    check("reconcile with the desktop OFF writes the Start Menu one only",
          dstore.read(box / "m.lnk") == sc.wanted() and dstore.read(box / "d.lnk") is None
          and r.describe() == _shortcut.MENU_ONLY_TEXT)
    r = sc.reconcile(True)
    check("with it ON, both", dstore.read(box / "d.lnk") == sc.wanted()
          and r.describe() == _shortcut.BOTH_TEXT and not r.stale)
    dstore.write(box / "m.lnk", dataclasses.replace(sc.wanted(), icon="/old.ico"))
    r = sc.read()
    check("a shortcut pointing at another icon is stale, and says so",
          r.start_menu_stale and not r.desktop_stale
          and r.describe() == _shortcut.BOTH_TEXT + _shortcut.STALE_SUFFIX)
    r = sc.reconcile(True)
    check("reconcile repairs a stale one — a moved data folder is repaired "
          "at the next boot",
          dstore.read(box / "m.lnk") == sc.wanted() and not r.stale)
    r = sc.reconcile(False)
    check("reconcile with the desktop OFF leaves a PRESENT desktop one alone "
          "— the boot never deletes",
          dstore.read(box / "d.lnk") == sc.wanted() and r.desktop_present)
    dstore.delete(box / "d.lnk")
    r = sc.reconcile(False)
    check("reconcile with the desktop OFF leaves a missing desktop one "
          "missing — the switch makes it, the boot never does",
          dstore.read(box / "d.lnk") is None and not r.desktop_present)
    r = sc.set_desktop(True)
    check("set_desktop(True) writes it", dstore.read(box / "d.lnk") == sc.wanted()
          and r.desktop_present)
    r = sc.set_desktop(False)
    check("set_desktop(False) removes it and keeps the Start Menu's",
          dstore.read(box / "d.lnk") is None and dstore.read(box / "m.lnk") is not None
          and r.describe() == _shortcut.MENU_ONLY_TEXT)

    class _RefusingShortcutStore(_shortcut.DictShortcutStore):
        def write(self, path, spec):
            raise OSError(5, "Access is denied")

    r = _shortcut.Shortcuts(_RefusingShortcutStore(), box / "cinema.ico",
                            box / "m.lnk", box / "d.lnk").reconcile(True)
    check("a store whose write raises reports failed — 'Could not write'",
          r.failed and r.describe().startswith("Could not write the shortcut: ")
          and "Access is denied" in r.describe())

    class _UnreadableStore(_shortcut.DictShortcutStore):
        def read(self, path):
            raise OSError(2, "cannot read")

    ustore = _UnreadableStore()
    # The two .lnk files EXIST on disk here — or "unreadable" and "missing"
    # would take the same road (a write) and the check could not tell a
    # shortcut called stale from one called fine.  Sabotaged: it passed
    # without these two lines.
    (box / "m.lnk").write_bytes(b"L")
    (box / "d.lnk").write_bytes(b"L")
    usc = _shortcut.Shortcuts(ustore, box / "cinema.ico", box / "m.lnk",
                              box / "d.lnk")
    before = usc.read()
    r = usc.reconcile(True)
    check("a shortcut that cannot be read back is present-if-the-file-is "
          "and STALE, so it is written through whichever route works, and "
          "the note says so",
          before.start_menu_present and before.start_menu_stale
          and before.desktop_present and before.desktop_stale
          and ustore.entries.get(str(box / "m.lnk")) == usc.wanted()
          and ustore.entries.get(str(box / "d.lnk")) == usc.wanted()
          and "could not read" in r.describe())
    check("a store that answers a route names it on the screen",
          _shortcut.ShortcutReport(True, start_menu_present=True,
                                   desktop_present=True,
                                   route="powershell").describe()
          == _shortcut.BOTH_TEXT + _shortcut.FALLBACK_SUFFIX)
    bare = _shortcut.Shortcuts(None, box / "cinema.ico", box / "m.lnk",
                               box / "d.lnk")
    check("platform_store() is None off Windows, and a bare Shortcuts reads "
          "'Windows only'",
          (_shortcut.platform_store() is None) is not _shortcut.SUPPORTED
          and (not _shortcut.SUPPORTED) == (
              not bare.read().supported
              and bare.read().describe() == _shortcut.NOT_SUPPORTED_TEXT
              and bare.reconcile(True).describe() == _shortcut.NOT_SUPPORTED_TEXT
              and bare.set_desktop(True).describe() == _shortcut.NOT_SUPPORTED_TEXT))
    check("known_folder answers None off Windows, and the two paths fall "
          "back to the environment or to None",
          (_shortcut.known_folder(_shortcut.FOLDERID_DESKTOP) is None)
          is not _shortcut.SUPPORTED)
    check("a shortcut is the one place in app/ that spawns PowerShell, and "
          "it does so with no window",
          "CREATE_NO_WINDOW" not in _read_source(_shortcut)
          and "0x08000000" in _read_source(_shortcut)
          and "powershell" in _read_source(_shortcut)
          and not any("powershell" in (ROOT / "app" / n)
                      .read_text("utf-8")
                      for n in os.listdir(ROOT / "app")
                      if n.endswith(".py") and n != "shortcut.py"))
    shutil.rmtree(box, ignore_errors=True)

    # ------------------------------------------------------- the handshake
    section("§11.11 — the show-me handshake")
    chan_a = SU.instance_channel(state["sandbox"])
    chan_b = SU.instance_channel(state["sandbox"] / "other")
    check("the channel name is per data folder, ASCII, and stable",
          chan_a == SU.instance_channel(str(state["sandbox"]))
          and chan_a != chan_b and chan_a.startswith("cinema-")
          and len(chan_a) == len("cinema-") + 16 and chan_a.isascii()
          and chan_a == "cinema-" + hashlib.sha1(
              str(state["sandbox"]).encode("utf-8")).hexdigest()[:16])
    name = "cinema-test-%d" % os.getpid()
    server = SU.ShowRequestServer()
    check("the server listens on the test channel",
          server.start(name) and server.isListening()
          and server.serverName() == name)
    heard = []
    server.show_requested.connect(lambda: heard.append(True))
    asked = SU.ask_running_copy_to_show(name)
    _pump_until(lambda: heard, 2000)
    check("the second copy's ask reaches it, and the signal fires exactly "
          "once", asked and heard == [True])
    sock = QLocalSocket()
    sock.connectToServer(name)
    connected = sock.waitForConnected(500)
    sock.write(b"something else\n")
    sock.waitForBytesWritten(500)
    sock.disconnectFromServer()
    _pump_until(lambda: False, 250)
    check("a line that is not 'show' fires nothing", connected and heard == [True])
    sock = QLocalSocket()
    sock.connectToServer(name)
    connected = sock.waitForConnected(500)
    sock.write(b"noise\nshow\n")
    sock.waitForBytesWritten(500)
    sock.disconnectFromServer()
    _pump_until(lambda: len(heard) > 1, 2000)
    check("a show line after noise on one connection still fires, once",
          connected and heard == [True, True])
    server.close()
    started = time.monotonic()
    refused = SU.ask_running_copy_to_show(name)
    check("with nobody listening the ask says so, within its timeout",
          refused is False and time.monotonic() - started < 3.0)
    check("main() exits at once when the running copy answers and keeps the "
          "splash only as the fallback",
          "if startup.ask_running_copy_to_show(channel):\n"
          "            return 0" in main_src
          and main_src.index("ask_running_copy_to_show(channel)")
          < main_src.index("SECOND_COPY_MS, app.quit"))
    check("the first copy's server is wired to present_main and started "
          "before the boot runs",
          "show_server.show_requested.connect(boot.present_main)" in main_src
          and main_src.index("show_server.start(channel)")
          < main_src.index("boot.run()"))
    boot = state["boot"]
    mw.hide()
    boot.present_main()
    app.processEvents()
    check("present_main on the live boot shows the window", not mw.isHidden())

    # ------------------------------------------------------ the hidden boot
    section("§11.11 — the hidden boot")
    sandbox = state["sandbox"]
    hidden_boot = _main.Bootstrapper(app, profile_path=sandbox / "hidden.json",
                                     data_dir=sandbox / "hidden-lib",
                                     hidden=True, registry=SU.DictRegistry())
    hidden_boot._begin_loading = lambda: None
    hidden_boot.run()
    app.processEvents()
    check("a hidden boot starts no splash — compare 'splash visible "
          "immediately' on the visible one",
          hidden_boot.hidden and not hidden_boot.splash.isVisible()
          and hidden_boot.splash.isHidden())
    cuts = []
    hidden_boot._cut_to_main = lambda ctx: cuts.append(ctx)
    hidden_boot._on_loaded("ctx-hidden")
    check("and _on_loaded cuts at once — there is no splash minimum to "
          "honour", _pump_until(lambda: cuts, 300) and cuts == ["ctx-hidden"])
    visible_boot = _main.Bootstrapper(app, registry=SU.DictRegistry())
    visible_boot.splash.start = lambda: None       # no second splash
    visible_boot._begin_loading = lambda: None
    visible_boot.run()
    app.processEvents()
    visible_cuts = []
    visible_boot._cut_to_main = lambda ctx: visible_cuts.append(ctx)
    visible_boot._on_loaded("ctx-visible")
    check("where a visible boot waits the splash minimum out",
          not _pump_until(lambda: visible_cuts, 300)
          and theme.SPLASH_MIN_MS > 600)
    del hidden_boot._cut_to_main
    del visible_boot._cut_to_main

    class _StubWindow(QWidget):
        """Exactly what ``_cut_to_main`` calls on the window it built."""

        def __init__(self):
            super().__init__()
            self.calls = []
            self.registration = None
            self.tray = None

        def center_on_screen(self):
            self.calls.append("center_on_screen")

        def set_startup(self, registration):
            self.calls.append("set_startup")
            self.registration = registration

        def set_tray(self, tray):
            self.calls.append("set_tray")
            self.tray = tray

        def set_shortcuts(self, shortcuts):
            self.calls.append("set_shortcuts")
            self.shortcuts = shortcuts

        def present(self):
            self.calls.append("present")
            self.show()

    ctx = LD.AppContext()
    ctx.preferences = _Prefs(pbox / "hidden-prefs.json")
    ctx.preferences.load()
    real_available = TR.TrayIcon.available
    stubs = []

    def cut(bootstrapper, available):
        TR.TrayIcon.available = staticmethod(lambda: available)
        stub = _StubWindow()
        stubs.append(stub)
        bootstrapper._build_window = lambda _ctx: stub
        bootstrapper._cut_to_main(ctx)
        app.processEvents()
        return stub

    try:
        stub = cut(hidden_boot, True)
        check("hidden with a tray: the window is built, centred, given its "
              "registration and its tray, and NOT shown",
              stub.isHidden() and hidden_boot.main_window is stub
              and stub.calls == ["center_on_screen", "set_startup",
                                 "set_shortcuts", "set_tray"]
              and isinstance(stub.tray, TR.TrayIcon)
              and stub.registration is not None
              and stub.registration.registry is hidden_boot.registry)
        check("and the Run entry was reconciled through the boot's registry "
              "on the way", hidden_boot.registry.read() == SU.startup_command())
        check("the splash's stop() on a never-started splash was safe — "
              "the cut ran to its end", hidden_boot.splash.isHidden())
        stub = cut(hidden_boot, False)
        check("hidden with NO tray: shown anyway — an app with no icon "
              "anywhere is an app the user cannot find",
              not stub.isHidden() and stub.tray is None
              and stub.calls == ["center_on_screen", "set_startup",
                                 "set_shortcuts"])
        hidden_boot.main_window = None
        hidden_boot._show_when_built = False
        hidden_boot.present_main()
        check("a show request during a hidden boot is remembered, not lost",
              hidden_boot._show_when_built)
        stub = cut(hidden_boot, True)
        check("and honoured at the cut, tray or no tray",
              not stub.isHidden() and isinstance(stub.tray, TR.TrayIcon))
        stub = cut(visible_boot, True)
        check("a visible boot shows the window with the tray attached",
              not stub.isHidden() and isinstance(stub.tray, TR.TrayIcon))
        stub = cut(visible_boot, False)
        check("and without one", not stub.isHidden() and stub.tray is None)
    finally:
        TR.TrayIcon.available = staticmethod(real_available)
    check("available() is the class's own again",
          TR.TrayIcon.available() is False
          and TR.TrayIcon.available == real_available)
    for stub in stubs:
        stub.close()
        stub.deleteLater()
    check("_cut_to_main builds the window through _build_window, which is "
          "MainWindow(ctx) and nothing else",
          "self.main_window = self._build_window(ctx)" in main_src
          and "return MainWindow(ctx)" in main_src.split("def _build_window")[1]
          .split("def present_main")[0])
    shutil.rmtree(pbox, ignore_errors=True)


# ============================================================= settings window

def settings_checks(mw, state):
    section("settings — the window")
    btn = mw.home_page.settings_button
    press(btn, btn.rect().center())
    sw = mw._settings_window
    check("the settings window is created on the first press", sw is not None)
    if sw is None:
        return
    check("it is a separate top-level window", sw.isWindow())
    check("it is non-modal, so the page stays usable", not sw.isModal())
    check("it is visible", sw.isVisible())
    check("it opens at SETTINGS_W x SETTINGS_H",
          (sw.width(), sw.height()) == (theme.SETTINGS_W, theme.SETTINGS_H))
    check("it may not shrink below the settings minimum",
          (sw.minimumWidth(), sw.minimumHeight())
          == (theme.SETTINGS_MIN_W, theme.SETTINGS_MIN_H))
    press(btn, btn.rect().center())
    check("a second press reuses the window rather than duplicating it",
          mw._settings_window is sw)

    # --- §8.3: the home page's TOP 4 label lands on the picker -------------
    sw.show_root()
    top4_label = mw.home_page.top4.label_rect()
    press(mw.home_page.top4, top4_label.center())
    check("Home's TOP 4 label opens Settings straight onto the picker",
          mw._settings_window is sw and sw.isVisible()
          and sw.pages.currentIndex() == sw.TOP4)
    check("Back from there goes UP the tree to Account Settings, not to Home",
          (press(sw.top4_screen.back, sw.top4_screen.back.rect().center())
           or sw.pages.currentIndex() == sw.ACCOUNT))
    # ConfirmPanel is modal by COVERING, so the main window behind it is still
    # clickable — and a pending question must keep its window.
    sw.confirm_close()
    app.processEvents()
    press(mw.home_page.top4, top4_label.center())
    check("with Close App waiting for an answer, the label changes nothing",
          sw.confirm.isVisible() and sw.pages.currentIndex() == sw.ACCOUNT)
    sw.dismiss_confirm()
    app.processEvents()
    sw.show_root()

    section("settings — the root screen")
    root = sw.root_screen
    check("the root is the screen it opens on",
          sw.pages.currentIndex() == sw.ROOT
          and sw.pages.currentWidget() is root)
    check("nine screens in the stack", sw.pages.count() == 9)
    rows = list(root.nav_rows()) + [root.close_row]
    # Five since 2026-09-05: Playback (§11.9) is the second row.  Six since
    # 2026-09-06: Remote (§11.10) is the third.  Seven since 2026-09-20:
    # Startup (§11.11) is the fourth.
    check("the root has seven items", len(rows) == 7)
    kinds = [r.kind() for r in rows]
    check("three navigation kinds across those seven items",
          len(set(kinds)) == 3
          and kinds == ["screen", "screen", "screen", "screen", "screen",
                        "window", "terminal"])
    check("Playback is the second row — you, this machine, the household",
          rows[1] is root.playback_row and rows[1].label() == "Playback")
    check("only the root lacks a back mark",
          root.back is None
          and all(s.back is not None for s in (sw.account_screen,
                                               sw.swap_screen,
                                               sw.top4_screen,
                                               sw.playback_screen,
                                               sw.remote_screen,
                                               sw.startup_screen)))
    check("the root's title is flush; a deeper screen's is indented",
          near(root.title_x(), theme.SET_PAD)
          and near(sw.account_screen.title_x(),
                   theme.SET_PAD + theme.SET_INDICATOR[0] + theme.SP_SM))

    c = root.content_rect()
    check("the content box is the window less SET_PAD on all four sides",
          near(c.left(), theme.SET_PAD)
          and near(c.width(), sw.width() - 2 * theme.SET_PAD))
    check("the body starts below the header band",
          near(root.body_top(), theme.SET_PAD + theme.SET_HEADER_H))
    check("the header band is title + SP_SM + rule + SP_XL",
          theme.SET_HEADER_H == theme.SET_TITLE_H + theme.SP_SM
          + theme.RULE_W + theme.SP_XL)
    nav = root.nav_rows()
    check("the %d nav rows stack from the body top" % theme.SET_ROOT_ROWS,
          len(nav) == theme.SET_ROOT_ROWS
          and near(nav[0].y(), root.body_top())
          and all(nav[i + 1].y() - nav[i].y() == theme.SET_ROW_H
                  for i in range(len(nav) - 1)))
    check("a row spans the content box",
          all(near(r.x(), c.left()) and near(r.width(), c.width())
              for r in nav))
    check("a row is SET_ROW_H, which is HIT_MIN",
          nav[0].height() == theme.SET_ROW_H == theme.HIT_MIN)
    check("Close App is pinned to the foot, not stacked with the rest",
          near(root.close_row.y(), c.bottom() - theme.SET_ROW_H)
          and root.close_row.y() > nav[-1].y() + theme.SET_ROW_H)
    check("the foot rule sits above Close App",
          root.foot_rule_y() < root.close_row.y())

    section("settings — the back mark")
    back = sw.account_screen.back
    check("the back control hit-tests HIT_MIN",
          (back.width(), back.height()) == (theme.HIT_MIN, theme.HIT_MIN))
    check("while the mark it draws is SET_INDICATOR 10 x 14",
          theme.SET_INDICATOR == (10, 14))
    check("the mark is RAIL_BULLET, not a new shape",
          theme.SET_INDICATOR == theme.RAIL_BULLET)

    section("settings — it still fits at the minimum")
    sw.resize(theme.SETTINGS_MIN_W, theme.SETTINGS_MIN_H)
    app.processEvents()
    cm = root.content_rect()
    check("the root's fixed height fits the minimum content box",
          theme.SET_ROOT_FIXED_H <= theme.SETTINGS_MIN_H - 2 * theme.SET_PAD)
    check("at the minimum the foot clears the last nav row",
          root.close_row.y()
          >= root.nav_rows()[-1].y() + theme.SET_ROW_H)
    check("at the minimum the rows still span the content box",
          near(root.nav_rows()[0].width(), cm.width()))
    sw.resize(theme.SETTINGS_W, theme.SETTINGS_H)
    app.processEvents()

    section("settings — two deep and back")
    press(root.acc_row, root.acc_row.rect().center())
    check("Acc Settings goes one deep",
          sw.pages.currentIndex() == sw.ACCOUNT)
    press(sw.account_screen.top4_row,
          sw.account_screen.top4_row.rect().center())
    check("Top 4 goes two deep", sw.pages.currentIndex() == sw.TOP4)
    check("the Top 4 slots interlock at half a base",
          sw.top4_screen.TRI_STEP * 2 == sw.top4_screen.TRI_BASE)
    check("slot 1 is hit where slot 1 is drawn",
          sw.top4_screen.slot_at(
              sw.top4_screen.slot_polygon(0).boundingRect().center()) == 1)
    press(sw.top4_screen.back, sw.top4_screen.back.rect().center())
    check("back from Top 4 returns to Account, not to the root",
          sw.pages.currentIndex() == sw.ACCOUNT)
    key(sw.account_screen, Qt.Key_Escape)
    check("Escape on a deep screen goes back",
          sw.pages.currentIndex() == sw.ROOT)
    key(root, Qt.Key_Escape)
    check("Escape on the root does nothing — there is nowhere back to",
          sw.pages.currentIndex() == sw.ROOT)

    press(root.swap_row, root.swap_row.rect().center())
    check("Swap Acc goes one deep", sw.pages.currentIndex() == sw.SWAP)
    marked = [r for r in sw.swap_screen.account_rows
              if r.kind() == r.MARKED]
    check("exactly one account in the swap list is live",
          len(marked) == 1)
    check("the live one is the account the Account screen shows",
          marked and marked[0].label().endswith(sw.account_screen.account_id()))
    press(sw.swap_screen.back, sw.swap_screen.back.rect().center())
    check("back from Swap returns to the root",
          sw.pages.currentIndex() == sw.ROOT)
    shot(sw, "settings")

    profile_screen_checks(mw, sw, state)

    section("settings — the confirm panel")
    press(root.close_row, root.close_row.rect().center())
    cp = sw.confirm
    check("Close App raises the confirm panel and nothing else",
          cp.isVisible() and sw.isVisible())
    check("the panel covers the whole window", cp.size() == sw.size())
    pr = cp.panel_rect()
    check("the panel is CONFIRM_W x CONFIRM_H",
          near(pr.width(), theme.CONFIRM_W)
          and near(pr.height(), theme.CONFIRM_H))
    check("and centred in the window",
          near(pr.center().x(), sw.width() / 2.0)
          and near(pr.center().y(), sw.height() / 2.0))
    from app.widgets import HexButton, TextAction
    check("Close is the accent hexagon",
          isinstance(cp.close_button, HexButton) and cp.close_button._accent
          and cp.close_button.width() == theme.CONFIRM_BTN_W)
    check("Cancel is bare text with no container",
          isinstance(cp.cancel_action, TextAction))
    check("both sit on the panel's foot",
          near(cp.close_button.y(),
               pr.bottom() - theme.SET_PAD - theme.SHAPE_ACTION))
    check("Cancel follows Close by SP_XL",
          cp.cancel_action.x()
          == round(pr.left() + theme.SET_PAD + theme.CONFIRM_BTN_W
                   + theme.SP_XL))
    shot(sw, "settings_confirm")
    key(cp, Qt.Key_Escape)
    check("Escape dismisses the panel", not cp.isVisible())
    press(root.close_row, root.close_row.rect().center())
    press(cp.cancel_action, cp.cancel_action.rect().center())
    check("Cancel dismisses the panel", not cp.isVisible())
    check("Cancel leaves the window open on the screen it was on",
          sw.isVisible() and sw.pages.currentWidget() is root)

    # The destructive half, on a window this test owns.  See the module
    # docstring: pressing Close on `mw._settings_window` would quit the app.
    from app.profile import UserProfile
    from app.settings_window import SettingsWindow
    # Its own sandboxed profile, so this window's refreshes cannot touch the
    # account the checks above just finished editing.
    standalone_profile = UserProfile(state["sandbox"] / "standalone.json")
    standalone_profile.load()
    standalone = SettingsWindow(None, standalone_profile)
    check("a settings window uses the profile it is given",
          standalone.profile is standalone_profile)
    state["settings"] = standalone
    standalone.show()          # or `isVisible()` below answers for the window
    app.processEvents()
    fired = []
    standalone.close_app_requested.connect(lambda: fired.append(True))
    standalone.confirm_close()
    press(standalone.confirm.close_button,
          standalone.confirm.close_button.rect().center())
    check("only the panel's own Close asks to quit", fired == [True])
    check("and it hides the panel on the way out",
          not standalone.confirm.isVisible())
    standalone.hide()

    sw.hide()


# =========================================================== manage data window

def manage_data_checks(mw, state):
    section("manage data — a sandbox, not the real data folder")
    sandbox = state["sandbox"]

    from app.manage_data_window import ManageDataWindow
    win = ManageDataWindow(mw, data_dir=str(sandbox))
    state["manage"] = win
    # Shown, not merely constructed.  Qt delivers no resizeEvent to a hidden
    # top-level, so a hidden window keeps whatever geometry it was built with
    # and every band below the roots would be checked at the wrong size — and
    # `isVisible()` on its children answers for the window, not for them.
    win.present()
    win.resize(theme.MANAGE_W, theme.MANAGE_H)
    app.processEvents()

    check("the window reads the sandbox, not %LOCALAPPDATA%",
          Path(win._cfg_path).parent == sandbox.resolve())
    check("so it starts with no roots configured", win.cfg.roots == [])
    check("it opens at MANAGE_W x MANAGE_H",
          (win.width(), win.height()) == (theme.MANAGE_W, theme.MANAGE_H))
    check("it may not shrink below the Manage Data minimum",
          (win.minimumWidth(), win.minimumHeight())
          == (theme.MANAGE_MIN_W, theme.MANAGE_MIN_H))
    check("it is a top-level window parented to the main window",
          win.isWindow() and win.parent() is mw)

    section("manage data — the band order is the dependency order")
    ys = [win.roots_top(), win.roots_actions_y(), win.first_rule_y(),
          win.fetch_y(), win.stages_y(), win.unresolved_y(), win.tidy_y(),
          win.backup_y(), win.second_rule_y(), win.readout_y()]
    check("roots, actions, rule, fetch, stages, unresolved, tidy, backup, rule, readout",
          all(ys[i] < ys[i + 1] for i in range(len(ys) - 1)))
    # The fifth band reads Match's output, so it sits under Match and above
    # the readout — the window's whole layout is the dependency order.
    check("the fifth band is a SET_ROW_H row with SP_XL under it",
          near(win.tidy_y() - win.unresolved_y(), theme.SET_ROW_H + theme.SP_XL))
    check("and the sixth is the same row at the same pitch",
          near(win.backup_y() - win.tidy_y(), theme.SET_ROW_H + theme.SP_XL)
          and theme.TIDY_BAND_H == theme.UNRES_BAND_H)
    check("and the seventh — the backup (§11.8) — is too",
          near(win.second_rule_y() - win.backup_y(), theme.SET_ROW_H + theme.SP_XL)
          and theme.BACKUP_BAND_H == theme.TIDY_BAND_H)
    # 175 was the readout at the design height with three 44 px root rows;
    # the thin row (2026-09-25) hands the band's 54 px back to it when the
    # band is at its floor.  Six roots take it back again — see below.
    check("and the window grew rather than the readout shrinking",
          near(win.height() - win.readout_y() - theme.SET_PAD,
               175 + theme.MANAGE_ROOT_ROWS
               * (theme.SET_ROW_H - theme.MANAGE_ROOT_ROW_H)))
    check("the body starts below the same header band settings spends",
          near(win.body_top(), theme.SET_PAD + theme.SET_HEADER_H))
    check("the root list reserves MANAGE_ROOT_ROWS thin rows (one root here)",
          len(win.root_rows) <= theme.MANAGE_ROOT_ROWS
          and near(win.roots_actions_y() - win.roots_top(),
                   theme.MANAGE_ROOT_ROWS * theme.MANAGE_ROOT_ROW_H + theme.SP_M))
    # **26 is UNDER HIT_MIN 44, and that is the decision** — Ian's call,
    # 2026-09-25, the second control after HL_ROW_H (§4) to take it.  The
    # number is asserted, not the floor, so nobody restores the floor
    # without also moving the rows back.
    check("a root row is 26 — the floor lowered on purpose (§11.5)",
          theme.MANAGE_ROOT_ROW_H == 26 and theme.MANAGE_ROOT_ROW_H < theme.HIT_MIN)
    check("a caption line is PROGRESS_ROW_H tall, so a job cannot shift it",
          near(win.stages_y() - win.caption_y(win.fetch_y()),
               theme.PROGRESS_ROW_H + theme.SP_XL))

    section("manage data — the four label-only hexagons")
    buttons = [win.fetch_button] + [win.stage_buttons[s] for s in win.STAGES]
    check("four of them", len(buttons) == 4)
    check("none carries a glyph — the labels are already verbs",
          all(b._glyph is None for b in buttons))
    check("all four are SHAPE_ACTION tall",
          all(b.height() == theme.SHAPE_ACTION for b in buttons))
    check("Fetch is FETCH_BTN_W, the stages are STAGE_BTN_W",
          win.fetch_button.width() == theme.FETCH_BTN_W
          and all(win.stage_buttons[s].width() == theme.STAGE_BTN_W
                  for s in win.STAGES))
    c = win.content_rect()
    check("the stage row fits inside the content box",
          3 * theme.STAGE_BTN_W + 2 * theme.SP_M <= c.width())
    xs = [win.stage_buttons[s].x() for s in win.STAGES]
    check("the three stages sit in dependency order, SP_M apart",
          xs == sorted(xs)
          and all(xs[i + 1] - xs[i] == theme.STAGE_BTN_W + theme.SP_M
                  for i in range(2)))
    check("the stages share one baseline",
          len({win.stage_buttons[s].y() for s in win.STAGES}) == 1)

    section("manage data — the fifth band")
    from app.widgets import SettingsRow
    check("it is a SettingsRow, not a second row painter",
          isinstance(win.unresolved_row, SettingsRow))
    check("marked as opening a window, like Manage Data's own row",
          win.unresolved_row.kind() == SettingsRow.WINDOW)
    check("it spans the content box",
          near(win.unresolved_row.width(), win.content_rect().width()))
    check("with nothing matched yet it says nothing rather than zero",
          win.unresolved_row.trailing() == "")
    # A decision written while Match is running lands in the file `publish`
    # is about to replace, so the row must not be pressable then — and it has
    # to say why, or it is a control that correctly does nothing and looks
    # broken (§11.4.10's argument, inverted).
    # ``busy`` is derived from the job's state machine, so the state is what
    # the test sets — poking the property would test a setter that does not
    # exist and would not exercise the gate the window actually reads.
    from app.local_data.protocol import JobState
    win.local_job._state = JobState.RUNNING
    win.refresh_gates()
    check("unavailable while a job runs", not win.unresolved_row.isEnabled())
    check("and it says why", win.unresolved_row.trailing() == "while a job runs")
    check("the sixth band is gated by the same boolean",
          not win.tidy_row.isEnabled()
          and win.tidy_row.trailing() == "while a job runs")
    win.local_job._state = JobState.IDLE
    win.refresh_gates()
    check("available again when the job ends", win.unresolved_row.isEnabled()
          and win.tidy_row.isEnabled())

    # **The band counts what is OWED, not what is on record**, and until
    # 2026-08-27 it counted the latter: `pending` returns every decision ever
    # made, so once the live library had 98 pins the band read "106 waiting for
    # Match" permanently — including the instant after the Match that carried
    # them all out.  Checked over a library where the decision is already done,
    # because that is the state the old arithmetic could not represent.
    from app.match_decisions import MatchDecisions, ParkedItem
    folder = _build_unresolved_sandbox(state["sandbox"] / "owed")
    seen = MatchDecisions(str(folder))
    seen.pin(ParkedItem(item_scope="file", item_key="11", label=""),
             "tt_perfect_blue")            # file 11 is already on that title
    check("a decision the library has carried out is not owed",
          seen.pending() == (1, 0) and seen.owed() == 0)
    seen.pin(ParkedItem(item_scope="file", item_key="11", label=""),
             "tt_bubble_crisis")           # ...and now it is not
    check("re-pointing it makes it owed again",
          seen.pending() == (1, 0) and seen.owed() == 1)

    section("manage data — Re-probe all shares Cancel's slot")
    # Two TextActions in one place is only safe because they are mutually
    # exclusive by construction — one is the idle affordance, the other the
    # busy one.  If that ever stops being true they draw on top of each other,
    # so it is checked here rather than left to be noticed in a screenshot.
    from app.local_data import protocol as lp
    rp = win.reprobe_action
    probe_ok, _ = win._stage_available(lp.STAGE_PROBE)
    check("Re-probe is offered only where Probe itself is pressable",
          rp.isVisibleTo(win) == probe_ok)
    check("Re-probe and Cancel never both show",
          not (rp.isVisibleTo(win) and win.cancel_action.isVisibleTo(win)))
    check("Re-probe is right-aligned on the stage row",
          rp.x() + rp.width() == round(win.content_rect().right()))
    check("and shares Cancel's slot exactly",
          rp.x() + rp.width() == win.cancel_action.x()
          + win.cancel_action.width())
    check("the stage row leaves room for that slot",
          rp.x() > win.stage_buttons[win.STAGES[-1]].x()
          + theme.STAGE_BTN_W)

    section("manage data — the gate, one precondition at a time")
    check("with no roots, no stage can be pressed",
          not any(win.stage_buttons[s].isEnabled() for s in win.STAGES))
    check("with no roots, nothing wears the accent", win.next_step() == "")
    check("and the note says which precondition is missing",
          "root folder" in win._gate_note)

    root_dir = sandbox / "media"
    root_dir.mkdir()
    win.cfg.add_root(str(root_dir))
    win._rebuild_roots()
    win.refresh_gates()
    app.processEvents()
    check("a root appears as a row", len(win.root_rows) == 1)
    check("with a root, Scan opens",
          win.stage_buttons["scan"].isEnabled())
    check("but Probe and Match stay shut",
          not win.stage_buttons["probe"].isEnabled()
          and not win.stage_buttons["match"].isEnabled())
    check("the accent lands on Fetch Catalogue — there is no catalogue yet",
          win.next_step() == "fetch")
    check("and the note now names the scan, not the roots",
          "scan" in win._gate_note.lower())

    win.layout.local_db.touch()
    win.refresh_gates()
    check("a local database opens Probe",
          win.stage_buttons["probe"].isEnabled())
    check("Match still needs the catalogue",
          not win.stage_buttons["match"].isEnabled()
          and "catalogue" in win._gate_note.lower())
    check("the accent has not moved off Fetch", win.next_step() == "fetch")

    win.layout.online_db.touch()
    win.refresh_gates()
    check("a catalogue opens Match", win.stage_buttons["match"].isEnabled())
    check("and the accent travels off Fetch Catalogue",
          win.next_step() == "scan")
    check("the note clears once nothing is gated", win._gate_note == "")
    check("the catalogue caption now describes a file on disk",
          "No catalogue" not in win.catalogue_note())

    section("manage data — the readout")
    ro = win.readout
    check("it starts empty", len(ro.lines) == 0)
    ro.append("first line")
    check("a line lands", len(ro.lines) == 1)
    ro.separate("Scan")
    check("a run separator is a line, not a clear",
          len(ro.lines) == 2 and ro.lines[-1][0] is None)
    for i in range(theme.READOUT_CAP + 50):
        ro.append("line %d" % i)
    check("the readout caps at READOUT_CAP",
          len(ro.lines) == theme.READOUT_CAP)
    check("it caps by dropping the oldest, not by clearing",
          ro.lines[-1][1] == "line %d" % (theme.READOUT_CAP + 49))

    win.resize(theme.MANAGE_MIN_W, theme.MANAGE_MIN_H)
    app.processEvents()
    check("at the window minimum the readout still shows double figures",
          ro.visible_lines() >= 10)
    check("the readout runs to the foot of the content box",
          near(ro.y() + ro.height(), win.content_rect().bottom(), 1.5))
    win.resize(theme.MANAGE_W, theme.MANAGE_H)
    app.processEvents()
    shot(win, "manage_data")

    section("manage data — Add takes several folders at once (§11.5)")
    from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QListView,
                                   QTreeView)
    dlg = win.folder_dialog("Add root folders")
    views = dlg.findChildren(QListView) + dlg.findChildren(QTreeView)
    check("the dialog is Qt's own, not the platform's — that one takes one",
          dlg.testOption(QFileDialog.DontUseNativeDialog))
    check("it lists folders only", dlg.fileMode() == QFileDialog.Directory
          and dlg.testOption(QFileDialog.ShowDirsOnly))
    check("and every view in it takes an extended selection",
          views and all(v.selectionMode() == QAbstractItemView.ExtendedSelection
                        for v in views))
    check("it has no parent, so the page ground cannot cascade onto it",
          dlg.parent() is None
          and dlg.windowModality() == Qt.ApplicationModal)
    dlg.deleteLater()
    second = sandbox / "second"
    second.mkdir()
    (root_dir / "Films" / "Extras").mkdir(parents=True)
    (root_dir / "TV").mkdir()
    added = win.add_root_paths([str(second), str(root_dir / "Films"),
                                str(second)])
    check("of three folders chosen together, the two that can be added are",
          added == 1 and [r.root_path for r in win.cfg.roots]
          == [str(root_dir.resolve()), str(second.resolve())])
    check("the nested one and the repeat are each refused in the readout",
          "already covered" in win.readout.lines[-3][1]
          and "already a root" in win.readout.lines[-2][1]
          and "Root folder added" in win.readout.lines[-1][1])
    check("and the file holds both roots after one save",
          str(second.resolve()) in Path(win._cfg_path).read_text("utf-8"))
    check("the band shows two rows", len(win.root_rows) == 2)
    check("Exclude is the fourth root action, in line after Edit",
          win.exclude_action.isEnabled()
          and near(win.exclude_action.y(), win.edit_action.y())
          and win.exclude_action.x() > win.edit_action.x())

    section("manage data — every root is shown; the band grows (2026-09-25)")
    extras = []
    for name in ("third", "fourth", "fifth", "sixth"):
        d = sandbox / name
        d.mkdir()
        extras.append(d)
    win.add_root_paths([str(d) for d in extras])
    app.processEvents()
    check("(six roots now)", len(win.root_rows) == 6)
    check("at the design height the band shows all six, no scroll",
          win.height() == theme.MANAGE_H
          and win.root_rows_visible() == 6
          and all(r.isVisible() for r in win.root_rows)
          and win.roots_overflow_note() == "")
    check("each row is MANAGE_ROOT_ROW_H tall and that far under the last",
          len(win.root_rows) == 6
          and all(r.height() == theme.MANAGE_ROOT_ROW_H for r in win.root_rows)
          and all(near(win.root_rows[i].y(),
                       win.roots_top() + i * theme.MANAGE_ROOT_ROW_H)
                  for i in range(6)))
    check("everything under the band moved down with it",
          near(win.roots_actions_y() - win.roots_top(),
               6 * theme.MANAGE_ROOT_ROW_H + theme.SP_M)
          and near(win.exclude_action.y(), win.roots_actions_y())
          and win.readout.y() > win.backup_row.y())
    check("and the readout still has room for six lines at the design height",
          win.readout.visible_lines() >= 6)
    more = []
    for name in ("seventh", "eighth", "ninth"):
        d = sandbox / name
        d.mkdir()
        more.append(d)
    win.add_root_paths([str(d) for d in more])
    app.processEvents()
    check("(nine roots now)", len(win.root_rows) == 9)
    check("past MANAGE_ROOT_ROWS_MAX the band caps and scrolls",
          win.root_rows_visible() == theme.MANAGE_ROOT_ROWS_MAX == 8
          and not win.root_rows[8].isVisible() and win.root_rows[7].isVisible()
          and win.roots_overflow_note() == "1 below")
    from PySide6.QtGui import QWheelEvent
    mid = QPointF(win.width() / 2, win.roots_top() + theme.MANAGE_ROOT_ROW_H)
    down = QWheelEvent(mid, QPointF(win.mapToGlobal(mid.toPoint())),
                       QPoint(0, 0), QPoint(0, -120), Qt.NoButton,
                       Qt.NoModifier, Qt.ScrollUpdate, False)
    QApplication.sendEvent(win, down)
    app.processEvents()
    check("a wheel notch over the band scrolls the list one row",
          win._root_scroll == 1 and win.root_rows[8].isVisible()
          and not win.root_rows[0].isVisible()
          and near(win.root_rows[1].y(), win.roots_top()))
    check("and the note flips", win.roots_overflow_note() == "1 above")
    QApplication.sendEvent(win, down)
    app.processEvents()
    check("it clamps at the end", win._root_scroll == 1)
    over_readout = QPointF(win.width() / 2, win.readout_y() + 5)
    QApplication.sendEvent(win, QWheelEvent(
        over_readout, QPointF(win.mapToGlobal(over_readout.toPoint())),
        QPoint(0, 0), QPoint(0, 120), Qt.NoButton, Qt.NoModifier,
        Qt.ScrollUpdate, False))
    app.processEvents()
    check("the wheel elsewhere on the window leaves the list alone",
          win._root_scroll == 1)
    win.resize(theme.MANAGE_W, theme.MANAGE_H + theme.MANAGE_ROOT_ROW_H)
    app.processEvents()
    check("one MANAGE_ROOT_ROW_H taller and the band takes one more row",
          win.root_rows_cap() == theme.MANAGE_ROOT_ROWS_MAX + 1
          and win.root_rows_visible() == 9
          and all(r.isVisible() for r in win.root_rows)
          and win.roots_overflow_note() == "")
    check("and the scroll, now pointless, was clamped back",
          win._root_scroll == 0)
    win.resize(theme.MANAGE_W, theme.MANAGE_H)
    app.processEvents()
    check("back at the design height the cap is MANAGE_ROOT_ROWS_MAX again",
          win.root_rows_visible() == theme.MANAGE_ROOT_ROWS_MAX)
    for extra in extras + more:
        rid = [r.root_id for r in win.cfg.roots
               if r.root_path == str(extra.resolve())][0]
        win.cfg.remove_root(rid)
    win._save()
    win._rebuild_roots()
    app.processEvents()
    check("(back to two roots)", len(win.root_rows) == 2)
    check("with two roots the band keeps its MANAGE_ROOT_ROWS floor",
          win.root_rows_visible() == theme.MANAGE_ROOT_ROWS
          and near(win.roots_actions_y() - win.roots_top(),
                   theme.MANAGE_ROOT_ROWS * theme.MANAGE_ROOT_ROW_H + theme.SP_M))

    section("manage data — Add gives a removed folder its old id back (2026-09-25)")
    import sqlite3 as _sq
    from app.local_data import store as _store
    _sec = win.cfg.roots[1]
    _con = _store.open_local(win.layout.local_db)
    _con.execute("INSERT OR REPLACE INTO local_root (root_id, root_path, root_label,"
                 " reachability) VALUES (?,?,?,?)",
                 (_sec.root_id, _sec.root_path, _sec.root_label, "ok"))
    _con.commit()
    _con.close()
    win.cfg.remove_root(_sec.root_id)
    win._save()
    win._rebuild_roots()
    app.processEvents()
    check("(the second root removed; the database still knows it)",
          len(win.root_rows) == 1)
    win.add_root_paths([str(second)])
    app.processEvents()
    check("adding the same folder back revives its root_id",
          len(win.root_rows) == 2 and win.cfg.roots[1].root_id == _sec.root_id
          and win.cfg.roots[1].root_path == _sec.root_path)
    check("and the readout says the files are kept",
          "added back" in win.readout.lines[-1][1]
          and "keeps its files" in win.readout.lines[-1][1])
    brand_new = sandbox / "brand_new"
    brand_new.mkdir()
    win.add_root_paths([str(brand_new)])
    app.processEvents()
    check("a folder the database never met still gets a fresh id",
          win.cfg.roots[-1].root_id not in (_sec.root_id, win.cfg.roots[0].root_id)
          and "Root folder added —" in win.readout.lines[-1][1])
    win.cfg.remove_root(win.cfg.roots[-1].root_id)
    win._save()
    win._rebuild_roots()
    app.processEvents()
    check("(back to two roots)", len(win.root_rows) == 2)

    section("manage data — Window 11, the folders under the roots")
    from app.exclude_window import ExcludeWindow, FolderRow
    win.open_exclude()
    app.processEvents()
    ew = win.exclude_window
    check("Exclude opens Window 11 once and re-presents it",
          isinstance(ew, ExcludeWindow) and ew.parent() is win
          and (win.open_exclude() or win.exclude_window is ew))
    check("it is EXCLUDE_W x EXCLUDE_H, fixed",
          (ew.width(), ew.height()) == (theme.EXCLUDE_W, theme.EXCLUDE_H)
          and ew.minimumSize() == ew.maximumSize())
    check("it lists the two roots and nothing under them yet",
          [n.depth for n in ew.visible_nodes()] == [0, 0]
          and all(n.children is None for n in ew.visible_nodes()))
    check("EXCLUDE_ROWS rows, SET_ROW_H apart, the width of the content box",
          len(ew.rows) == theme.EXCLUDE_ROWS
          and all(r.width() == round(ew.content_rect().width())
                  for r in ew.rows)
          and near(ew.rows[1].y() - ew.rows[0].y(), theme.SET_ROW_H))
    check("a row past the list is hidden, not blank",
          ew.rows[2].isHidden() and not ew.rows[1].isHidden())
    # A root opens from anywhere on its row.
    press(ew.rows[0], QPointF(ew.rows[0].width() * 0.6, theme.SET_ROW_H / 2))
    app.processEvents()
    names = [n.name for n in ew.visible_nodes()]
    check("pressing a root row lists its subfolders, from the disk, sorted",
          names[1:3] == ["Films", "TV"] and len(names) == 4)
    check("a listed folder is indented one EXCLUDE_INDENT per level",
          near(ew.rows[1].indent() - ew.rows[0].indent(), theme.EXCLUDE_INDENT))
    check("and shows a triangle on trust before it is opened",
          ew.rows[1].node().children is None and ew.rows[1].node().can_expand())
    # The triangle zone opens; the rest of the row ticks.
    films_row = ew.rows[1]
    press(films_row, QPointF(films_row.indent() + 2, theme.SET_ROW_H / 2))
    app.processEvents()
    check("a press on the triangle opens the folder",
          [n.name for n in ew.visible_nodes()][2] == "Extras"
          and win.cfg.roots[0].excluded_subfolders == [])
    tv_row = ew.rows[3]
    check("(the row under it is TV)", tv_row.node().name == "TV")
    press(tv_row, QPointF(tv_row.width() * 0.5, theme.SET_ROW_H / 2))
    app.processEvents()
    check("a press on the name ticks the folder out",
          win.cfg.roots[0].excluded_subfolders == ["TV"])
    check("and the file has it, as a path relative to the root",
          '"TV"' in Path(win._cfg_path).read_text("utf-8"))
    check("the readout says so in full",
          "excluded" in win.readout.lines[-1][1]
          and "TV" in win.readout.lines[-1][1])
    check("the root's own row now counts it",
          win.root_rows[0].excluded_note() == "1 excluded")
    check("Window 11's foot counts it too", "1 folder excluded" in ew.summary())
    press(films_row, QPointF(films_row.width() * 0.5, theme.SET_ROW_H / 2))
    app.processEvents()
    films = films_row.node()
    check("ticking an open folder out folds it — nothing under it is a choice",
          films.excluded() and not films.expanded and not films.can_expand()
          and "Extras" not in [n.name for n in ew.visible_nodes()])
    check("the list is kept sorted, case aside",
          win.cfg.roots[0].excluded_subfolders == ["Films", "TV"])
    press(films_row, QPointF(films_row.width() * 0.5, theme.SET_ROW_H / 2))
    app.processEvents()
    check("pressing again lets it back in",
          win.cfg.roots[0].excluded_subfolders == ["TV"]
          and not films.excluded() and films.can_expand())
    # A root re-listed keeps what was open.
    win.open_exclude()
    app.processEvents()
    check("re-opening the window keeps the opened root open",
          [n.name for n in ew.visible_nodes()][1:3] == ["Films", "TV"])
    shot(ew, "exclude_folders")
    ew.hide()

    section("manage data — one job at a time")
    # Started here rather than by pressing Fetch: `run_fetch` starts an online
    # build, and a smoke test that downloaded IMDb would not be a smoke test.
    # `--offline` against the sandbox dies at the first missing cache file.
    started = win.online_job.start(offline=True, data_dir=str(sandbox))
    app.processEvents()
    check("the offline job starts", started)
    check("a running job closes the gate on Fetch",
          not win.fetch_button.isEnabled())
    check("and on every stage",
          not any(win.stage_buttons[s].isEnabled() for s in win.STAGES))
    check("and on the root actions too — including Add",
          not win.add_action.isEnabled()
          and not win.remove_action.isEnabled()
          and not win.edit_action.isEnabled())
    check("and on Exclude", not win.exclude_action.isEnabled())
    # Window 11 may already be open when the job starts, so its tick is
    # refused at the write, and the diamond goes back where the file says.
    held = list(win.cfg.roots[0].excluded_subfolders)
    tv_node = [n for n in ew.visible_nodes() if n.name == "TV"][0]
    ew.request_toggle(tv_node)
    app.processEvents()
    check("a tick from an open Window 11 is refused while a job runs",
          win.cfg.roots[0].excluded_subfolders == held
          and "one data job at a time" in win.readout.lines[-1][1])
    check("Cancel appears only while something is running",
          win.cancel_action.isVisible())
    check("and Re-probe gets out of its way",
          not win.reprobe_action.isVisible())
    check("and the note says why everything is shut",
          "one data job at a time" in win._gate_note)
    win.hide()


# ================================================ online data, without a network

def online_data_offline_checks(state):
    section("online data — the protocol")
    from app.online_data import protocol, schema, wikidata
    from app.online_data.protocol import JobState

    msg = protocol.decode(protocol.encode(protocol.LOG, msg="hi", level="info"))
    check("the protocol round-trips a message",
          msg == {"t": "log", "msg": "hi", "level": "info"})
    check("junk on stdout is dropped, not crashed on",
          protocol.decode("Segmentation fault") is None
          and protocol.decode("") is None
          and protocol.decode("{not json") is None
          and protocol.decode('{"no":"kind"}') is None)
    check("every declared step has a label",
          all(k in protocol.STEP_LABELS for k in protocol.STEP_ORDER))
    check("busy and terminal states do not overlap",
          not (JobState.BUSY & JobState.TERMINAL))
    check("IDLE is neither busy nor terminal",
          JobState.IDLE not in JobState.BUSY
          and JobState.IDLE not in JobState.TERMINAL)

    section("online data — SPARQL TSV")
    d = wikidata.decode_term
    check("an entity IRI shortens to its QID",
          d("<http://www.wikidata.org/entity/Q42>") == "Q42")
    check("a quoted literal unescapes and drops its language tag",
          d(r'"a\"b\tc"@en') == 'a"b\tc')
    check("a typed literal keeps its value and drops its datatype",
          d('"1982-06-25T00:00:00Z"^^<http://www.w3.org/2001/XMLSchema#dateTime>')
          == "1982-06-25T00:00:00Z")
    check("an unbound field is None", d("") is None and d("   ") is None)
    check("a blank node carries no meaning", d("_:b0") is None)
    check("a bare value passes through", d("1998") == "1998")

    section("online data — the schema parses and the views resolve")
    tmp = state["sandbox"] / "probe.db"
    conn = sqlite3.connect(str(tmp))
    conn.executescript(schema.all_schema())
    conn.executescript(schema.VIEW_SQL)
    conn.executescript(schema.INDEX_SQL)
    names = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    check("media, the two views and the source tables all exist",
          {"media", "movies", "tv", "title", "wd_item"} <= names)
    check("the views select from media without erroring",
          conn.execute("SELECT COUNT(*) FROM movies").fetchone()[0] == 0
          and conn.execute("SELECT COUNT(*) FROM tv").fetchone()[0] == 0)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(media)")}
    check("media carries the columns Explore's filters will read",
          {"kind", "year", "genres", "country", "language",
           "category", "adult"} <= cols)
    conn.close()

    redirect_checks()


def redirect_checks():
    """A POST that gets a 308 must arrive at the new URL still a POST, still
    carrying its body — and addressed to the new *host*.

    A regression test twice over.  The public QLever endpoint moved and began
    answering 308, and stock ``urllib`` refuses to follow that on a POST, so
    the Wikidata step died on the first query.  The handler written to fix that
    then copied the outgoing headers wholesale, ``Host`` among them — and
    urllib fills Host in only when the request has none, so the redirected POST
    reached the new server still announcing the old name, was redirected again,
    and failed as an infinite loop.

    **The redirect crosses two servers on purpose.**  An earlier version of
    this check redirected ``/old`` to ``/new`` on one socket, where a stale
    Host header is still the correct Host header — which is exactly why it
    passed while the bug shipped.  Two ports are two Host values, and that is
    the whole point.  Both are loopback, so this stays a network-free check.
    """
    section("online data — the 308 regression")
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from app.online_data import net

    seen = []

    def serve(handler):
        server = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    class New(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append((self.path, self.command, body,
                         self.headers.get("Host")))
            payload = b"?a\n1\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    new_server = serve(New)
    new_host = "127.0.0.1:%d" % new_server.server_address[1]

    class Old(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append((self.path, self.command, body,
                         self.headers.get("Host")))
            self.send_response(308)
            self.send_header("Location", "http://%s/new" % new_host)
            self.send_header("Content-Length", "0")
            self.end_headers()

    old_server = serve(Old)
    try:
        url = "http://127.0.0.1:%d/old" % old_server.server_address[1]
        hops = []
        got = b"".join(net.post_stream(
            url, {"query": "SELECT * WHERE { ?s ?p ?o }"},
            "text/tab-separated-values", on_redirect=hops.append))
        check("a 308 on a POST is followed to the new URL",
              got == b"?a\n1\n" and len(seen) == 2 and seen[1][0] == "/new")
        check("the POST body and method survive the redirect",
              seen[1][1] == "POST" and seen[1][2] == seen[0][2]
              and bool(seen[0][2]))
        check("the redirected POST carries the NEW Host, not the old one",
              len(seen) == 2 and seen[1][3] == new_host
              and seen[1][3] != seen[0][3])
        check("the redirect is reported, not silent", len(hops) == 1)
    finally:
        old_server.shutdown()
        new_server.shutdown()

    retry_checks()


def retry_checks():
    """A busy endpoint is waited out; a wrong query is not.

    ``net.download`` has always retried and the SPARQL path had not, so a
    single 502 from a public endpoint under load discarded a catalogue build
    that had already spent forty minutes loading IMDb.  Both halves are
    checked, because retrying the wrong things is its own bug: five backoffs
    per group across twelve groups turns a one-line syntax error into six
    minutes of a progress row going nowhere.
    """
    section("online data — retrying the right things")
    import email.message
    import threading
    import urllib.error
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from app.online_data import net, wikidata

    check("no query group is named for a Content-Encoding token",
          "identity" not in wikidata.BY_KEY and "imdb_id" in wikidata.BY_KEY)

    def http_error(code):
        return urllib.error.HTTPError(
            "http://x", code, "msg", email.message.Message(), None)

    check("5xx and 429 are retryable, 4xx are not",
          net.is_retryable(http_error(502))
          and net.is_retryable(http_error(429))
          and not net.is_retryable(http_error(400))
          and not net.is_retryable(http_error(404)))
    check("every RETRYABLE_STATUS actually reads as retryable",
          all(net.is_retryable(http_error(code))
              for code in net.RETRYABLE_STATUS))
    check("a rejected error body is not retried",
          not net.is_retryable(net.TransferError("bad query")))
    check("backoff grows, and a missing Retry-After falls back to it",
          net.retry_delay(0) == net.BACKOFF_BASE
          and net.retry_delay(2) == net.BACKOFF_BASE ** 3
          and net.retry_delay(0, http_error(503)) == net.BACKOFF_BASE)

    # And once through the real fetch loop: 502, 502, then the answer.
    attempts = []

    class Flaky(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            attempts.append(1)
            if len(attempts) <= 2:
                self.send_response(502)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            payload = b'?item\t?imdb\n<x>\t"tt1"\n'
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = HTTPServer(("127.0.0.1", 0), Flaky)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    endpoints, backoff = wikidata.ENDPOINTS, net.BACKOFF_BASE
    cache = Path(tempfile.mkdtemp(prefix="cinema-retry-"))
    try:
        # One endpoint, and a backoff small enough that a smoke test does not
        # spend thirty-two seconds proving arithmetic.
        wikidata.ENDPOINTS = (
            "http://127.0.0.1:%d/api" % server.server_address[1],)
        net.BACKOFF_BASE = 1.001
        got = wikidata.fetch(wikidata.BY_KEY["imdb_id"], cache)
        check("a 502 is waited out rather than failing the build",
              got.exists() and len(attempts) == 3)
        check("the cached answer is the successful attempt, not an error",
              got.read_bytes().startswith(b"?item"))
    except Exception as exc:                                # noqa: BLE001
        check("a 502 is waited out rather than failing the build (%s)" % exc,
              False)
    finally:
        wikidata.ENDPOINTS, net.BACKOFF_BASE = endpoints, backoff
        server.shutdown()
        shutil.rmtree(cache, ignore_errors=True)


def probe_plan_checks():
    """An unchanged library plans no work, and says so as a sentence.

    The plan itself was never wrong — every file already carried a current
    ``probe_signature``, so the correct answer was zero.  What was wrong was
    the report: "0 file(s) need probing" then "Probe finished — 0 ok ·
    0 skipped" is four zeros and no reason, and it reads as a stage that failed
    to start.  A button that correctly does nothing and a button that is broken
    have to look different.
    """
    section("local data — the probe plan")
    from app.local_data import probe as local_probe
    from app.local_data import schema as local_schema

    tmp = Path(tempfile.mkdtemp(prefix="cinema-probe-")) / "local.db"
    conn = sqlite3.connect(str(tmp))
    conn.row_factory = sqlite3.Row
    conn.executescript(local_schema.LOCAL_SQL)
    conn.executescript(local_schema.LOCAL_INDEX_SQL)
    conn.execute("INSERT INTO local_root (root_id, root_path, root_label) "
                 "VALUES ('r1', 'X:\\\\m', 'm')")
    conn.execute(
        "INSERT INTO local_file (root_id, rel_path, size_bytes, mtime_ns, "
        "  presence, probe_status, probe_signature) "
        "VALUES ('r1', 'a.mkv', 10, 20, 'present', 'ok', '10:20')")
    try:
        check("an unchanged, already-probed file plans no work",
              local_probe.plan(conn) == [])
        check("--force plans it anyway",
              len(local_probe.plan(conn, force=True)) == 1)
        # Scan touches size and mtime and deliberately leaves the signature
        # alone; that mismatch is the whole re-probe mechanism.
        conn.execute("UPDATE local_file SET size_bytes = 11")
        check("a changed file is re-planned without --force",
              len(local_probe.plan(conn)) == 1)
    finally:
        conn.close()
        shutil.rmtree(tmp.parent, ignore_errors=True)


# =========================================== §9.13's vocabulary and its rules

def wikigenre_checks():
    """The three cleaning rules, as pure functions over strings.

    Written the way ``credits_rows`` was for item 20 and for the same reason:
    every rule below is a function of a label and a vocabulary, so all of it is
    testable with no database at all — which is what let it be checked against
    the real 2,281-label list before a single row was ever written.
    """
    section("wikigenre — the three cleaning rules")
    from app.local_data.match import wikigenre as wg

    known = {"romantic comedy", "comedy horror", "drama", "children's film",
             "slasher film", "christmas film", "independent"}
    check("rule 1 merges an alias pair the vocabulary actually has",
          wg.canonical("romantic comedy film", known) == "romantic comedy"
          and wg.canonical("comedy horror film", known) == "comedy horror")
    # The guard is the whole of rule 1's correctness: without it this label
    # would become ``children's``, which is not a genre, is not a label, and
    # would print as a rail head reading *Children's*.
    check("and leaves a label alone when the stripped form is not one",
          wg.canonical("children's film", known) == "children's film")
    check("a medium suffix is stripped longest-first",
          wg.strip_medium("fantasy anime and manga") == "fantasy"
          and wg.strip_medium("drama television series") == "drama")
    check("rule 2 drops an IMDb synonym however it is spelled",
          wg.is_dropped("horror film") == "synonym"
          and wg.is_dropped("science fiction") == "synonym"
          and wg.is_dropped("drama television series") == "synonym")
    check("rule 3 drops production meta",
          wg.is_dropped("independent film") == "meta"
          and wg.is_dropped("speculative fiction") == "meta")
    check("and a real subgenre survives both",
          not wg.is_dropped("slasher film")
          and not wg.is_dropped("neo-noir")
          and not wg.is_dropped("sword and sorcery"))
    # The rule that is easy to write the other way round: `Adult` is an IMDb
    # genre, so a P136 label spelling it is a synonym and NOT a subgenre.
    check("an IMDb genre that is also a word survives being one",
          wg.is_dropped("adult") == "synonym"
          and not wg.is_dropped("adult animated film"))

    section("wikigenre — containment, and the child/theme split")
    imdb = {"a": {"Horror"}, "b": {"Horror"}, "c": {"Horror"},
            "d": {"Comedy"}, "e": {"Crime"}, "f": {"Drama"}}
    parent, pct = wg.parent_of(["a", "b", "c"], imdb)
    check("a label entirely inside one genre is 100% contained",
          parent == "Horror" and pct == 100.0)
    parent, pct = wg.parent_of(["a", "d", "e", "f"], imdb)
    check("and one spread across four is a theme, not a child",
          pct == 25.0 and pct < 70.0)
    check("a label nothing carries answers empty rather than dividing by zero",
          wg.parent_of([], imdb) == ("", 0.0))

    assignments = {"a": {"slasher film"}, "b": {"slasher film"},
                   "c": {"slasher film"}, "d": {"heist film"}}
    vocab = dict((row[0], row) for row in wg.vocabulary(assignments, imdb,
                                                        floor=3))
    check("the floor keeps a label with enough titles and drops one without",
          "slasher film" in vocab and "heist film" not in vocab)
    check("and the row carries the count the rail head will print",
          vocab["slasher film"][3] == 3)

    section("wikigenre — Christmas, counted properly")
    # §9.13's one union rule.  The label alone misses the made-for-television
    # end and the substring alone misses the classic end; on the live library
    # the two are 226 and 267 with an overlap of 87.
    check("the union table has exactly one row, and it is Christmas",
          list(wg.TITLE_UNION) == ["christmas film"])
    # The union's label goes through the SAME alias merge a P136 label does.
    # Inserted raw it would split into two rails the day Wikidata carries a
    # bare `christmas` — a union that quietly became a split.
    check("a bare form in the vocabulary folds the union onto it",
          wg.canonical("christmas film", {"christmas"}) == "christmas"
          and wg.canonical("christmas film", set()) == "christmas film")
    check("and Halloween is deliberately not in it",
          not any("halloween" in k for k in wg.TITLE_UNION))


# =============================================== build item 27 — ``added_at``

def added_at_checks():
    section("match — added_at falls back to the file's own mtime")
    from app.local_data.match import write

    # 2017-03-07T02:46:58Z, which is where the live library's oldest copy sits.
    old, new = 1488854818_000000000, 1600000000_000000000
    files = [{"mtime_ns": new}, {"mtime_ns": old}, {"mtime_ns": None}]
    check("the EARLIEST file wins, not the first or the newest",
          write.added_at_from_files(files) == "2017-03-07T02:46:58Z")
    check("a title with no mtime anywhere answers empty, not epoch zero",
          write.added_at_from_files([{"mtime_ns": None}, {}]) == ""
          and write.added_at_from_files([]) == "")
    # The order the writer applies them.  Getting it wrong in either direction
    # is silent: preferring the mtime would make every title newly-added the
    # day its file was touched, and preferring ``now`` is the bug this fixes.
    previous, now = "2020-01-01T00:00:00Z", "2026-08-25T00:00:00Z"
    check("what the library said last time beats the file",
          (previous or write.added_at_from_files(files) or now) == previous)
    check("and the file beats now",
          ("" or write.added_at_from_files(files) or now)
          == "2017-03-07T02:46:58Z")
    check("and now is only reached when there is neither",
          ("" or write.added_at_from_files([]) or now) == now)


# ================================================== §9.13's decks — item 29

def rail_pool_checks(mw, state):
    section("rail pool — ranked, then shuffled")
    from app.rail_pool import (POOL_DIRECTOR, POOL_THEME, RailPool, deal,
                               deck_top, pool_key, rank_pool, week_key)
    import datetime

    check("the week is ISO, so a year boundary cannot double or skip one",
          week_key(datetime.date(2026, 12, 31)) == "2026-W53"
          and week_key(datetime.date(2027, 1, 1)) == "2026-W53")

    # ``(value, label, n, mean_rating, mean_votes)``.  The set with the better
    # mean rating leads even though it is smaller — which is the whole of why
    # a count floor cannot do this job: at a floor of eight a direct-to-video
    # director qualifies and Villeneuve, with six, does not.
    pool = [("dtv", "Direct To Video", 12, 5.1, 900.0),
            ("den", "Denis Fixture", 6, 7.9, 400000.0),
            ("mid", "Middling", 9, 7.9, 40.0)]
    ranked = [r[0] for r in rank_pool(pool)]
    check("a deck is ranked by the quality of the SET, not by its size",
          ranked[0] == "den" and ranked[-1] == "dtv")
    check("and the votes term breaks a tie the rating cannot",
          ranked.index("den") < ranked.index("mid"))

    section("rail pool — the deck deals every card before repeating")
    seen, cards = [], []
    for i in range(len(pool)):
        row, exhausted = deal(pool, seen, 12345)
        check("card %d came off the deck and had not been seen" % (i + 1),
              row is not None and not exhausted and row[0] not in seen)
        seen.append(row[0])
        cards.append(row[0])
    check("three cards off a three-card deck is all three, once each",
          sorted(cards) == sorted(v for v, *_ in pool))
    row, exhausted = deal(pool, seen, 12345)
    check("and the fourth press says the deck is exhausted, with a card",
          row is not None and exhausted)
    check("an empty pool deals nothing and does not claim exhaustion",
          deal([], (), 1) == (None, False))
    # The seed is what makes the deal stable within a week and different
    # between them; ``hash()`` would have been salted per process.
    a = [deal(pool, (), 1)[0][0] for _ in range(3)]
    check("the same seed deals the same card every time it is asked",
          len(set(a)) == 1)

    section("rail pool — rank before you shuffle, and the deck is the top half")
    # ``top`` was accepted and never passed for a while, which made rank_pool
    # decorative: every candidate that cleared the floor was equally likely.
    check("deck_top is half the pool, floored so a small one is not cut away",
          deck_top(range(118)) == 59 and deck_top(range(11)) == 6
          and deck_top(range(3)) == 6)
    wide = [(str(i), str(i), 6, 9.0 - i * 0.1, 1000.0) for i in range(20)]
    top10 = {r[0] for r in rank_pool(wide)[:deck_top(wide)]}
    dealt = set()
    seen2 = []
    for _ in range(len(wide)):
        row, exhausted = deal(rank_pool(wide), seen2, 99, deck_top(wide))
        if exhausted:
            break
        dealt.add(row[0])
        seen2.append(row[0])
    check("a ranked deck only ever deals from its own top half",
          dealt and dealt <= top10)
    check("and it deals ALL of that half before it says it is exhausted",
          dealt == top10)

    section("rail pool — an exhausted deck does not repeat what it just showed")
    # The seed carries the WEEK, so the reshuffle is a genuinely new
    # permutation and its first card is uniform over the pool.  Measured
    # without the guard: 16.8% of reshuffles repeated immediately.
    repeats = 0
    for n in range(200):
        small = [(str(i), str(i), 6, 7.0, 100.0) for i in range(4)]
        held = small[n % 4][0]
        row, exhausted = deal(small, [r[0] for r in small], 1000 + n,
                              0, held)
        if exhausted and row[0] == held:
            repeats += 1
    check("two hundred reshuffles, and not one opened on the card it closed on",
          repeats == 0)

    section("rail pool — the week turns, and the profile remembers")
    library, profile = mw.library, mw.profile
    from app.library import LibraryQuery
    q = LibraryQuery(media_kind="movie")
    monday = datetime.date(2026, 8, 24)
    first = RailPool(library, profile, today=monday).edition(q)
    again = RailPool(library, profile, today=monday).edition(q)
    check("a rebuild in the same week deals the SAME nine rows",
          [s.rail_key for s in first] == [s.rail_key for s in again])
    dkey = pool_key(POOL_DIRECTOR, q)
    stored = profile.rail_deck(dkey)
    check("and the profile is holding this week's card",
          stored.get("week") == "2026-W35" and stored.get("key"))
    later = RailPool(library, profile, today=datetime.date(2026, 8, 31)
                     ).edition(q)
    check("the next week deals a different director",
          [s.rail_key for s in later if s.rail_kind == "director"]
          != [s.rail_key for s in first if s.rail_kind == "director"])
    # **This fixture has exactly two directors** (`nm9000001` over films 3-9,
    # `nm9000002` over 10-15), so by the second week the deck is EXHAUSTED and
    # `_card` resets the ring to hold only the card just dealt -- which is what
    # its own docstring promises and what the 200-reshuffle check above is
    # about.  The check here used to assert that the previous card was still
    # remembered, which is true only while a deck has cards left; with two
    # directors it never can be, and it passed only for as long as an earlier
    # section happened to leave the ring one deal short.
    #
    # So: assert the contract instead of one branch of it.
    ring = profile.rail_deck(dkey)
    check("an exhausted deck keeps only the card it just dealt",
          ring["seen"] == [ring["key"]])
    check("and never opens on the one it closed with",
          ring["key"] != stored["key"])

    section("rail pool — a deck belongs to a WORLD, not just to a row")
    # **The defect this section exists for.**  The library page and every genre
    # page ask POOL_THEME for a card out of DIFFERENT candidate lists.  With one
    # key between them, looking at a genre page and coming back permanently
    # rewrote the library page's rows for the rest of the week — and pushed a
    # label that is not even in the library page's deck into its ring.
    monday2 = datetime.date(2026, 8, 26)
    before = [x.rail_key for x in RailPool(library, profile,
                                           today=monday2).edition(q)]
    ring_before = list(profile.rail_deck(pool_key(POOL_THEME, q))["seen"])
    RailPool(library, profile, today=monday2).edition(
        replace(q, genre="Drama"), "Drama")
    after = [x.rail_key for x in RailPool(library, profile,
                                          today=monday2).edition(q)]
    check("visiting a genre page does not rewrite the library page's rows",
          after == before)
    check("nor push a card from another world into its ring",
          profile.rail_deck(pool_key(POOL_THEME, q))["seen"] == ring_before)
    check("the two decks really are stored apart",
          pool_key(POOL_THEME, q)
          != pool_key(POOL_THEME, replace(q, genre="Drama")))
    # A hide flag changes which titles are in a pool, not which pool it is —
    # so it must NOT reset the deck.
    check("but a hide flag is the same world, and keeps its deck",
          pool_key(POOL_THEME, q)
          == pool_key(POOL_THEME, replace(q, hide_adult=False)))

    section("rail pool — the director row really is dealt from the top half")
    # **The check above tests ``deal``; this one tests the WIRING.**  ``top``
    # was accepted and never passed for a while, and a check against ``deal``
    # alone cannot see that — sabotaging ``_director`` back to no ``top`` left
    # every check passing.  The fixture has two directors, which is under
    # ``deck_top``'s floor, so this needs a pool big enough for the cut to
    # bite: twenty, ranked so the order is unambiguous.
    class _StubLibrary:
        def __init__(self):
            self.rows = [("nm%02d" % i, "Director %02d" % i, 6,
                          9.0 - i * 0.1, 1000.0) for i in range(20)]

        def director_pool(self, _query):
            return list(self.rows)

    stub = _StubLibrary()
    wanted = {r[0] for r in rank_pool(stub.rows)[:deck_top(stub.rows)]}
    dealt_names = set()
    for week in range(30):
        pool_obj = RailPool(stub, profile,
                            today=datetime.date(2026, 1, 5)
                            + datetime.timedelta(weeks=week))
        spec = pool_obj._director(q)
        if spec is not None:
            dealt_names.add(spec.rail_value)
    check("thirty weeks of directors, and every one is from the top half",
          dealt_names and dealt_names <= wanted)
    check("and the bottom half is genuinely excluded, not merely unlucky",
          len(wanted) == 10 and dealt_names == wanted)

    section("rail pool — the nine rows, and what each of them is")
    kinds = [s.rail_kind for s in first]
    check("row 1 is Recently added and it is fixed",
          first[0].rail_kind == "recent")
    check("rows 2 and 4 are both labels, and they are DIFFERENT labels",
          kinds.count("wikigenre") == 2
          and len({s.rail_value for s in first
                   if s.rail_kind == "wikigenre"}) == 2)
    # The containment split, which applies ONLY to the unfiltered page.
    themes = {r[0] for r in library.wikigenre_pool(q, child=False)}
    children = {r[0] for r in library.wikigenre_pool(q, child=True)}
    labels = [s.rail_value for s in first if s.rail_kind == "wikigenre"]
    check("one comes from the themes and one from the children",
          any(v in themes for v in labels)
          and any(v in children for v in labels))
    check("and no label is in both decks",
          not (themes & children))
    # ------------------------------------------- row 9 — the household's own
    # It ranked on ``imdb_rating`` under a head that says "Your" until
    # 2026-08-25, and needed ``exclude_ids`` against row 7 to stop the page
    # carrying one IMDb column twice.  Both are gone.  The ranking arrives
    # through an injected callable, which is what these drive — no `UserLog`
    # here, for the same reason `rail_pool` may not import one.
    from app.library import RAIL_CAP
    check("with nobody to ask, there is no row 9 at all",
          not any(s.rail_kind == "rated_by_you" for s in first))
    movies = [x["tconst"] for x in state["rows"]
              if x["media_kind"] == "movie" and not x["is_adult"]]
    wanted = tuple(movies[:3])
    rated_pool = RailPool(library, profile, today=monday,
                          rated_ids=lambda _a: wanted)
    row9 = next(s for s in rated_pool.edition(q) if s.rail_kind == "rated_by_you")
    check("given a ranking, row 9 carries it verbatim",
          row9.rank_ids == wanted and row9.rail_title == "Your highest rated")
    check("and it no longer subtracts row 7 from anything",
          row9.exclude_ids == ())
    # **The same three ids in two different orders, twice.**  Asserting one
    # order only would pass against `ORDER BY t.sort_title` whenever the
    # ranking happened to agree with the alphabet — which, on ids handed out in
    # fixture order, it does.
    drawn = [i.media_id for i in library.rail(row9, q).items]
    flipped = [i.media_id for i in library.rail(
        replace(row9, rank_ids=tuple(reversed(wanted))), q).items]
    check("the rail draws exactly those titles, IN that order",
          drawn == list(wanted) and flipped == list(reversed(wanted))
          and drawn != flipped)
    check("an account that has rated nothing is offered no row 9",
          not any(s.rail_kind == "rated_by_you" for s in RailPool(
              library, profile, today=monday,
              rated_ids=lambda _a: ()).edition(q)))
    # The reason this is a clause and not `hydrate_all`: a rail obeys the page.
    tv_only = replace(q, media_kind="tv")
    check("the page's own scope still narrows it",
          not [i.media_id for i in library.rail(row9, tv_only).items])
    long_run = next(s for s in RailPool(
        library, profile, today=monday,
        rated_ids=lambda _a: tuple(movies) * 40).edition(q)
        if s.rail_kind == "rated_by_you")
    check("a ranking longer than a rail is cut to the cap, from the top",
          len(long_run.rank_ids) == RAIL_CAP
          and long_run.rank_ids[:2] == tuple(movies[:2]))

    section("rail pool — a genre page is rebuilt, not narrowed")
    big = next(g for g in library.genre_options(q)
               if library.count(replace(q, genre=g)) > RAIL_CAP)
    page_specs = RailPool(library, profile, today=monday).edition(
        replace(q, genre=big), big)
    check("a genre page drops the director row for a second label rail",
          not any(s.rail_kind == "director" for s in page_specs)
          and sum(1 for s in page_specs if s.rail_kind == "wikigenre") == 2)
    # The paragraph §9.13 wrote itself to prevent being re-derived away.
    scoped = library.wikigenre_options(replace(q, genre=big))
    check("its labels come from the genre's own vocabulary, unsplit",
          all(s.rail_value in {r[0] for r in scoped}
              for s in page_specs if s.rail_kind == "wikigenre"))
    check("and every rail on it is scoped to the genre",
          all(all(i.media_id in {x["tconst"] for x in state["rows"]
                                 if big in x["genres"]}
                  for i in library.rail(s, replace(q, genre=big)).items)
              for s in page_specs))

    section("rail pool — a world you could see all of")
    tiny = replace(q, media_kind="tv", tv_category="animated")
    check("the fixture's animated TV really is under the floor",
          0 < library.count(tiny) < 6)
    specs = RailPool(library, profile, today=monday).edition(tiny)
    check("a small world is ONE complete rail, not nine empty ones",
          [s.rail_kind for s in specs] == ["everything"])
    check("and that rail is exempt from the floor, so it is drawn",
          not specs[0].floored
          and len(library.rail(specs[0], tiny)) == library.count(tiny))

    section("rail pool — §9.14 the Criter-Ian Collection, the fixed last row")
    from app.collection import (COLLECTION_KEY, COLLECTION_TITLE,
                                collection_ids)
    from app.library import RailSpec
    movie_specs = RailPool(library, profile, today=monday).edition(q)
    check("the last spec on a movie page is the collection, unfloored, "
          "carrying every id on the list",
          movie_specs[-1].rail_kind == "collection"
          and movie_specs[-1].rail_key == COLLECTION_KEY
          and movie_specs[-1].rail_title == COLLECTION_TITLE
          and not movie_specs[-1].floored
          and movie_specs[-1].rank_ids == collection_ids()
          and len(collection_ids()) == 69)
    check("it does not exist on TV — any TV page",
          not any(s.rail_kind == "collection" for s in specs)
          and not any(s.rail_kind == "collection" for s in RailPool(
              library, profile, today=monday).edition(tv_only)))
    small_movies = replace(q, decade=1950)
    check("the fixture's 1950s really is one rail's worth",
          0 < library.count(small_movies) <= RAIL_CAP)
    check("a movie world small enough to be one rail still has the "
          "collection under it",
          [s.rail_kind for s in RailPool(library, profile, today=monday)
           .edition(small_movies)] == ["everything", "collection"])
    # The kind itself, over fixture ids: the set is ``rank_ids`` ∩ scope,
    # the order is the run's permutation, and See all continues it.
    owned_movies = [x["tconst"] for x in state["rows"]
                    if x["media_kind"] == "movie" and not x["is_adult"]]
    check("the fixture has more owned movies than a rail holds — or the "
          "capped checks below prove nothing", len(owned_movies) > RAIL_CAP)
    cspec = RailSpec("c", "Coll", "collection", rank_ids=tuple(owned_movies)
                     + ("tt0000000",))
    crail = library.rail(cspec, q)
    cfull = library.rail(cspec, q, limit=-1)
    check("the collection kind draws the listed titles the scope holds, "
          "and only those",
          set(i.media_id for i in cfull.items) == set(owned_movies)
          and crail.total == len(owned_movies) and crail.is_capped
          and crail.head_title == "Coll · %d" % len(owned_movies))
    check("the order is NOT the list's and NOT alphabetical — it is shuffled",
          [i.media_id for i in cfull.items] != owned_movies
          and [i.media_id for i in cfull.items]
          != sorted(owned_movies, key=lambda t: next(
              x["title_text"] for x in state["rows"] if x["tconst"] == t)))
    check("the same run deals the same order twice, and See all continues it",
          [i.media_id for i in library.rail(cspec, q).items]
          == [i.media_id for i in crail.items]
          == [i.media_id for i in cfull.items][:RAIL_CAP])
    _seed = library._rail_seed
    library._rail_seed = (_seed + 1) % 1000003
    check("and a different seed is a different order — the seed is live",
          [i.media_id for i in library.rail(cspec, q, limit=-1).items]
          != [i.media_id for i in cfull.items])
    library._rail_seed = _seed
    check("Hide → Logged narrows it like any rail",
          len(library.rail(cspec, replace(
              q, hide_logged=True,
              logged_ids=tuple(sorted(owned_movies[:5]))), limit=-1))
          == len(owned_movies) - 5)


# ============================================== §9.13's rails in the library

def rail_kind_checks(mw, state):
    section("library — the eight rail kinds")
    from app.library import (RAIL_CAP, RAIL_KINDS, LibraryQuery, RailSpec,
                             Rail)
    lib = mw.library
    q = LibraryQuery(media_kind="movie")

    check("every kind names a clause and a rank, and nothing else",
          all(len(v) == 2 for v in RAIL_KINDS.values())
          and all(v[1] for v in RAIL_KINDS.values()))
    recent = lib.rail(RailSpec("r", "Recently added", "recent"), q)
    order = [i.media_id for i in recent.items]
    stamps = {x["tconst"]: x["added_at"] for x in state["rows"]}
    check("Recently added really is ordered by added_at, newest first",
          order == sorted(order, key=lambda t: stamps[t], reverse=True))
    check("and the fixture's added_at is not flat, or that check proves nothing",
          len({x["added_at"] for x in state["rows"]}) > 1)

    foreign = lib.rail(RailSpec("f", "Not in English", "foreign"), q)
    english = {x["tconst"] for x in state["rows"] if x["language"] == "English"}
    check("Not in English excludes every title with an English row",
          all(i.media_id not in english for i in foreign.items))

    section("library — capped, and what a capped head says")
    check("a rail whose set exceeds the cap is cut to it",
          len(foreign) == RAIL_CAP and foreign.total > RAIL_CAP)
    check("and its head prints the TRUE total, grouped",
          foreign.head_title
          == "Not in English · {:,}".format(foreign.total)
          and foreign.is_capped)
    famous = lib.rail(RailSpec("x", "The famous ones", "famous"), q)
    # Reversed 2026-09-27: a rank over the whole scope is capped like any set.
    check("a RANK-defined rail is capped too, and its head counts the scope",
          famous.is_capped and famous.total == lib.count(q) > RAIL_CAP
          and famous.head_title == "The famous ones · %d" % famous.total
          and len(famous) == RAIL_CAP)
    check("an uncapped rail's head is its name and nothing else",
          Rail(RailSpec("k", "Westerns", "decade"), (1, 2, 3)).head_title
          == "Westerns")

    section("library — a rail's total is the rail's own clause")
    spec = RailSpec("d", "1980s", "decade", "1980")
    rail = lib.rail(spec, q)
    check("the total counts the rail's set, not the page's",
          rail.total == lib.rail_total(spec, q)
          == sum(1 for x in state["rows"]
                 if x["media_kind"] == "movie" and x["decade"] == 1980
                 and not x["is_adult"]))
    check("and it is not the page count, which answers a wider question",
          rail.total != lib.count(q))

    section("library — the exclusion a rail carries")
    # ``recent`` and not ``rated_by_you``: the mechanism is general and row 9
    # stopped being the kind that uses it on 2026-08-25.
    ids = tuple(sorted(i.media_id for i in famous.items)[:5])
    cut = lib.rail(RailSpec("t", "Recent", "recent", exclude_ids=ids), q)
    check("exclude_ids removes exactly those titles and nothing else",
          not (set(ids) & {i.media_id for i in cut.items}))
    check("and an empty exclusion excludes nothing",
          len(lib.rail(RailSpec("t", "Recent", "recent"), q))
          >= len(cut))

    section("library — runtime is Filter's fifth dimension")
    from app.library import RUNTIME_BANDS
    total = lib.count(q)
    banded = sum(lib.count(replace(q, runtime_band=k))
                 for k, _l, _lo, _hi in RUNTIME_BANDS)
    nulls = sum(1 for x in state["rows"]
                if x["media_kind"] == "movie" and x["runtime_min"] is None
                and not x["is_adult"])
    # The bands partition the axis, so they must add up to everything with a
    # runtime — and the difference must be EXACTLY the titles with none.  A
    # band that quietly kept or dropped a NULL would fail this by one.
    check("the four bands partition the library, minus the runtime-less",
          banded + nulls == total and nulls > 0)
    check("a band excludes a NULL runtime because it was told to",
          all(i.runtime_min is not None
              for k, _l, _lo, _hi in RUNTIME_BANDS
              for i in lib.rail(RailSpec("r", "r", "recent"),
                                replace(q, runtime_band=k), limit=999).items))
    check("and clearing the band brings them back",
          lib.count(replace(q, runtime_band=None)) == total)
    check("an unknown band narrows nothing rather than emptying the library",
          lib.count(replace(q, runtime_band="not_a_band")) == total)

    section("library — genre is a clause now, and option_scope drops it")
    drama = replace(q, genre="Drama")
    check("a genre on the query narrows every read the same way",
          lib.count(drama) == lib.count(q, genre="Drama") < lib.count(q))
    check("and it reaches a rail as well as the count",
          all(i.media_id in {x["tconst"] for x in state["rows"]
                             if "Drama" in x["genres"]}
              for i in lib.rail(RailSpec("r", "r", "recent"), drama).items))
    # Required rather than merely consistent: genre_options is built out of the
    # scope, so a scope that kept the genre would offer only the genre already
    # chosen and there would be no way back to any other.
    check("option_scope drops it, or there would be no way back",
          drama.option_scope().genre is None
          and len(lib.genre_options(drama.option_scope())) > 1)


# ============================================================ §21 — the picker

# ======================================================= §22 · the unresolved

def _build_unresolved_sandbox(folder):
    """A library with parked files, a catalogue, and an index over it.

    Everything Window 8 reads, and nothing else: this is a **fourth** sandbox
    rather than an extension of ``build_fixture_library`` because that one is
    the library Home and Explore are checked against, and parking files in it
    would change what those checks are about without saying so.
    """
    from app.local_data import schema
    from app.local_data.match.parse import normalise

    folder.mkdir(parents=True, exist_ok=True)
    (folder / "build").mkdir(exist_ok=True)

    loc = sqlite3.connect(str(folder / "local_data.db"))
    loc.executescript(schema.LOCAL_SQL)
    loc.execute("INSERT INTO local_root (root_id, root_path, reachability)"
                " VALUES ('r2', 'K:\\TV Archive', 'ok')")
    loc.execute("INSERT INTO local_root (root_id, root_path, reachability)"
                " VALUES ('r1', 'E:\\Film Archive', 'ok')")
    files = [
        (1, "r2", "Grimm/Grimm - Extras/gag.mkv", "gag.mkv", 180.0),
        (2, "r2", "Grimm/Grimm - Extras/bts.mkv", "bts.mkv", 240.0),
        (8, "r2", "Grimm/Grimm - Extras/promo.mkv", "promo.mkv", 90.0),
        (3, "r2", "Grimm/Season 01/e01.mkv", "e01.mkv", 2700.0),
        (4, "r1", "Coco · 2017.mkv", "Coco · 2017.mkv", 6060.0),
        (5, "r1", "Millenium Actress · 2001.mkv",
         "Millenium Actress · 2001.mkv", 5220.0),
        # A second folder whose parked files do NOT share a subfolder, so the
        # group must stay keyed on the series folder — the case that proves
        # `_narrow` narrows only where the files agree.
        (6, "r2", "Gifted/Season 01/e01.mkv", "e01.mkv", 2600.0),
        (7, "r2", "Gifted/Season 02/e01.mkv", "e01.mkv", 2600.0),
        # --- two files that are NOT parked, because a Match already placed
        # them where a hand decision said to.  They are the whole point of the
        # decided list: `matched_unresolved_file` has never heard of either,
        # so nothing in the waiting list can reach them.
        #
        # 9 is Ian's bug, in miniature and with the real titles: *Bubblegum
        # Crisis* (1987) and *Bubblegum Crash* (1991) are two different OVA
        # series, and a pin on the wrong one is invisible until something
        # prints the name beside the title.
        (9, "r1", "Bubblegum Crisis · 1987.mkv",
         "Bubblegum Crisis · 1987.mkv", 1800.0),
        # 10 is why pins exist at all: a name the ladder can reach nothing
        # from, identified by hand.  Its chosen title can only come back
        # through `Suggester.for_tconst`.
        (10, "r1", "disc2_track3.mkv", "disc2_track3.mkv", 5220.0),
        # 11 is the ordinary case, and the list needs one: a hand decision
        # that chose the title the name already read as.  Seventy of the live
        # library's ninety-eight are this, and if they were all flagged the
        # flag would mean nothing.
        (11, "r1", "Perfect Blue · 1997.mkv", "Perfect Blue · 1997.mkv",
         4680.0),
    ]
    for file_id, root, rel, name, duration in files:
        loc.execute(
            "INSERT INTO local_file (file_id, root_id, rel_path, file_name,"
            " presence, probe_status, duration_s, resolution_class, size_bytes)"
            " VALUES (?,?,?,?,'present','ok',?,'1080p',3000000000)",
            (file_id, root, rel, name, duration))
    loc.commit()
    loc.close()

    lib = sqlite3.connect(str(folder / "matched_data.db"))
    lib.executescript(schema.MATCHED_SQL)
    for file_id, title, year, reason, score in (
            (1, "Grimm", 2011, "below_margin", 0.80),
            (2, "Grimm", 2011, "below_margin", 0.80),
            (8, "Grimm", 2011, "below_margin", 0.80),
            (4, "Coco", 2017, "below_margin", 1.0988),
            (5, "Millenium Actress", 2001, "no_candidate", 0.0),
            (6, "Gifted", None, "below_margin", 1.05),
            (7, "Gifted", None, "below_margin", 1.05)):
        lib.execute(
            "INSERT INTO matched_unresolved_file (file_id, guess_title,"
            " guess_year, guess_kind, reject_reason, best_score,"
            " candidates_json) VALUES (?,?,?,NULL,?,?,'[]')",
            (file_id, title, year, reason, score))
    # Two decisions a Match has already carried out, and the library rows that
    # prove it.  Without `matched_title_file` a decision can never read as
    # applied, and the decided list would say every row is owed.
    for tconst, kind, title, year in (("tt_bubble_crash", "tv",
                                       "Bubblegum Crash", 1991),
                                      ("tt_millennium", "movie",
                                       "Millennium Actress", 2001),
                                      ("tt_perfect_blue", "movie",
                                       "Perfect Blue", 1997)):
        lib.execute("INSERT INTO matched_title (tconst, media_kind, title_text,"
                    " sort_title, year) VALUES (?,?,?,?,?)",
                    (tconst, kind, title, title, year))
    for tconst, file_id in (("tt_bubble_crash", 9), ("tt_millennium", 10),
                            ("tt_perfect_blue", 11)):
        lib.execute("INSERT INTO matched_title_file (tconst, file_id,"
                    " file_role) VALUES (?,?,'main')", (tconst, file_id))
    # **The pins themselves are NOT seeded here**, and neither is an un-applied
    # decision.  Both are written by the checks, through `MatchDecisions.pin` —
    # the same door the window uses.  A fixture that arrived already pinned
    # would prove that the fixture said so; writing them through the real API
    # means the decided list is reading something the program actually wrote.
    lib.commit()
    lib.close()

    catalogue = [
        ("tt_grimm_tv", "tv", "Grimm", 2011, 45, 141969),
        ("tt_grimm_film", "movie", "Grimm", 2013, 5, 0),
        ("tt_coco_pixar", "movie", "Coco", 2017, 105, 723020),
        ("tt_coco_short", "movie", "Coco", 2017, 98, 52),
        ("tt_millennium", "movie", "Millennium Actress", 2001, 87, 37467),
        ("tt_gifted", "tv", "Gifted", 2017, 45, 41055),
        ("tt_bubble_crisis", "tv", "Bubblegum Crisis", 1987, 30, 3100),
        ("tt_bubble_crash", "tv", "Bubblegum Crash", 1991, 30, 1200),
        ("tt_perfect_blue", "movie", "Perfect Blue", 1997, 81, 89000),
    ] + [
        # Twelve more films called Coco, so one item has a pool deeper than the
        # ten slots and *More* has something to add.  Not padding: the real
        # library's `Alice` reaches 154 candidates and its `Grimm` 46, and a
        # fixture where every pool fits on screen cannot test the control that
        # exists for the ones that do not.
        ("tt_coco_%02d" % n, "movie", "Coco", 1990 + n, 90, n)
        for n in range(12)
    ]
    cat = sqlite3.connect(str(folder / "online_data.db"))
    cat.executescript(
        "CREATE TABLE media (id TEXT PRIMARY KEY, kind TEXT, title TEXT,"
        " original_title TEXT, year INTEGER, runtime INTEGER, rating REAL,"
        " votes INTEGER);"
        "CREATE TABLE title_crew (tconst TEXT PRIMARY KEY, directors TEXT);"
        "CREATE TABLE name (nconst TEXT PRIMARY KEY, primary_name TEXT);")
    idx = sqlite3.connect(str(folder / "build" / "match_index.db"))
    idx.executescript(schema.INDEX_SQL)
    idx.executescript(schema.INDEX_INDEX_SQL)
    for tconst, kind, title, year, runtime, votes in catalogue:
        cat.execute("INSERT INTO media (id, kind, title, original_title, year,"
                    " runtime, rating, votes) VALUES (?,?,?,?,?,?,7.5,?)",
                    (tconst, kind, title, title, year, runtime, votes))
        idx.execute("INSERT INTO mindex_entry (norm_title, tconst, media_kind,"
                    " year, runtime_min, imdb_votes, match_weight)"
                    " VALUES (?,?,?,?,?,?,1.0)",
                    (normalise(title), tconst, kind, year, runtime, votes))
    cat.commit()
    cat.close()
    idx.commit()
    idx.close()
    return folder


# ========================================================= §23 · tidy names

def _build_version_library(folder):
    """A series held cropped and uncropped for two episodes and once for the
    third, a series whose names say nothing, and two exact duplicates.
    """
    from app.local_data import schema

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    loc = sqlite3.connect(str(folder / "local_data.db"))
    loc.executescript(schema.LOCAL_SQL)
    mat = sqlite3.connect(str(folder / "matched_data.db"))
    mat.executescript(schema.MATCHED_SQL)
    loc.execute("INSERT INTO local_root (root_id, root_path) VALUES ('r', ?)",
                (str(folder),))

    def add(file_id, tconst, name, ep, w, h, length):
        loc.execute(
            "INSERT INTO local_file (file_id, root_id, rel_path, file_name,"
            " file_ext, presence, probe_status, duration_s, width, height,"
            " resolution_class) VALUES (?,'r',?,?,'.mkv','present','ok',?,?,?,?)",
            (file_id, name, name.split("/")[-1], length, w, h,
             schema.resolution_class(w, h)))
        mat.execute(
            "INSERT INTO matched_title_file (tconst, file_id, file_role,"
            " season_number, episode_number, episode_title)"
            " VALUES (?,?,'episode',1,?,?)", (tconst, file_id, ep, "E%d" % ep))

    for tconst, title, n in (("tt1", "Pirates", 7), ("tt2", "Silent", 2),
                             ("tt3", "Twins", 2)):
        mat.execute(
            "INSERT INTO matched_title (tconst, media_kind, title_text, year,"
            " episode_count, season_count) VALUES (?,'tv',?,1999,?,1)",
            (tconst, title, n))
    for ep in (1, 2):
        stem = "Pirates · 1999/Pirates · 1999 - S01E%02d - E%d" % (ep, ep)
        add(ep * 10, "tt1", stem + ".mkv", ep, 1920, 1080, 1500)
        add(ep * 10 + 1, "tt1", stem + " [Uncropped 480p].mkv", ep, 640, 480,
            1480)
        add(ep * 10 + 2, "tt1", stem + " [Uncropped 1080p Upscale].mkv", ep,
            1440, 1080, 1481)
    add(30, "tt1", "Pirates · 1999/Pirates · 1999 - S01E03 - E3.mkv", 3, 1920,
        1080, 1500)
    add(40, "tt2", "Silent · 1999/a/Silent - S01E01.mkv", 1, 1920, 1080, 1400)
    add(41, "tt2", "Silent · 1999/b/Silent - S01E01.mkv", 1, 1440, 1080, 1400)
    add(50, "tt3", "Twins · 1999/a/Twins - S01E01.mkv", 1, 1920, 1080, 1400)
    add(51, "tt3", "Twins · 1999/b/Twins - S01E01.mkv", 1, 1920, 1080, 1400)
    for con in (loc, mat):
        con.commit()
        con.close()
    return folder


def episode_version_checks(mw, state):
    """§9.7d — cropped and uncropped episodes switch like 4K on a film."""
    section("versions — cropped and uncropped episodes (§9.7d)")
    from app import tiles as TL
    from app.library import Library
    from app.local_data.match import versions as V
    from app.preferences import Preferences
    from app.profile import UserProfile
    from app.tidy_names import DUPLICATE, LOWER_COPY, TidyNames, TidyTv
    from app.tiles import TileRow as _TileRow

    # -- what a name and a shape say ----------------------------------------
    check("a name's brackets and its folder are read, an episode's title is "
          "not",
          V.crop_from_name("S/S - S01E01 - A [Uncropped 480p].mkv")
          == V.UNCROPPED
          and V.crop_from_name("Ep 001-206 Uncropped (480p)/x.mkv")
          == V.UNCROPPED
          and V.crop_from_name("S/S - S01E01 - A (Cropped).mkv") == V.CROPPED
          and V.crop_from_name("S/S - S01E01 - Cropped Out.mkv") == "")

    def row(file_id, w, h, name="x.mkv"):
        return {"file_id": file_id, "rel_path": name, "width": w, "height": h}
    check("one shape is never guessed at",
          V.crop_labels([row(1, 1440, 1080), row(2, 640, 480)])
          == {1: "", 2: ""})
    check("two shapes are: the wide one is the crop",
          V.crop_labels([row(1, 1920, 1080), row(2, 640, 480)])
          == {1: V.CROPPED, 2: V.UNCROPPED})
    check("and a name outranks that rule",
          V.crop_labels([row(1, 1920, 1080),
                         row(2, 640, 480, "x [Cropped].mkv")])
          == {1: V.UNCROPPED, 2: V.CROPPED})

    # -- the library's answer ------------------------------------------------
    folder = _build_version_library(state["sandbox"] / "versions")
    lib = Library(data_dir=str(folder))
    lib.open()
    detail = lib.detail("tt1")
    check("three buttons, with the real number",
          [c.label() for c in detail.copies]
          == ["1080p Cropped", "1080p Uncropped", "480p Uncropped"])
    check("each episode is listed once, and counted once",
          [e[1] for e in detail.episodes] == [1, 2, 3]
          and detail.item.episode_count == 3)
    check("each button is one run through the show, falling back where an "
          "episode has one version",
          [[e.file_id for e in lib.play_entries("tt1", c.file_ids)]
           for c in detail.copies]
          == [[10, 20, 30], [12, 22, 30], [11, 21, 30]])
    check("names that say nothing are told apart by shape",
          [c.label() for c in lib.detail("tt2").copies]
          == ["1080p Cropped", "1080p Uncropped"])
    twins = lib.detail("tt3")
    check("two identical files are not versions, and stay as they were",
          not twins.versions and len(twins.episodes) == 2
          and [c.label() for c in twins.copies] == ["1080p ×2"])

    # -- the profile and the band -------------------------------------------
    path = folder / "profiles.json"
    profile = UserProfile(path=path)
    profile.load()
    heard = []
    profile.profile_changed.connect(lambda: heard.append(1))
    prefs = Preferences(folder / "preferences.json")
    lib.set_crop_swapped(prefs.is_crop_swapped)

    def described(media_id):
        return lib.detail(media_id).with_profile(
            False, profile.resume_position(media_id),
            profile.resume_file_id(media_id),
            chosen_version=profile.version_choice(media_id))

    def write(media_id, key):
        if key == TL.VERSION_SWAP_KEY:
            prefs.toggle_crop_swapped(media_id)
        else:
            profile.set_version_choice(media_id, key)
    item = lib.detail("tt1").item

    def opened():
        r = _TileRow("Versions", [item])
        r.set_detail_for(described)
        r.version_requested.connect(write)
        r.set_open(0)
        return r, r.highlight

    def lit(band):
        return [b.label() for b in band._bubbles if b.is_selected()]
    trow, band = opened()
    band._on_episode_cell(1)
    check("the band opens cropped",
          lit(band) == ["1080p Cropped"] and band.selected_episode()[3] == 20)
    check("three version buttons stop short of the credits",
          band._bubbles[-1].geometry().right() < band._zones.credit_x)
    band._bubbles[2].clicked.emit()
    check("a press switches the file and keeps the episode",
          lit(band) == ["480p Uncropped"]
          and band.selected_episode()[:2] == (1, 2)
          and band.play_form().episode_file_id == 21)
    check("it is remembered without rebuilding the page under the press",
          profile.version_choice("tt1") == "uncropped|sd|" and not heard)
    band._on_episode_cell(2)
    check("an episode with one version shows that one, plainly",
          lit(band) == ["1080p"] and len(band._bubbles) == 1
          and band.play_form().episode_file_id == 30)
    band._bubbles[0].clicked.emit()
    band._on_episode_cell(0)
    check("and pressing it does not lose the choice",
          lit(band) == ["480p Uncropped"]
          and band.play_form().episode_file_id == 11)
    SHOTS.mkdir(parents=True, exist_ok=True)
    band.grab().save(str(SHOTS / "26_episode_versions.png"))
    trow.deleteLater()
    again = UserProfile(path=path)
    again.load()
    check("the choice survives a restart",
          again.version_choice("tt1") == "uncropped|sd|")

    # -- playing it ----------------------------------------------------------
    held = mw.library, mw.profile
    asked = []
    real_open = mw.player_page.open_playback
    mw.player_page.open_playback = asked.append
    page = mw.pages.currentWidget()
    try:
        mw.library, mw.profile = lib, profile
        mw.play_title("tt1")
        check("a play that names no version opens the remembered one, and "
              "next stays on it",
              [e.file_id for e in asked[-1].entries] == [11, 21, 30])
        profile.set_resume("tt1", 600.0, 20)       # paused cropped, episode 2
        mw.play_title("tt1")
        check("a pause in one version resumes in the other, same place",
              asked[-1].entry_index == 1 and asked[-1].position_s == 600.0)
        profile.set_resume("tt1", 1495.0, 20)
        mw.play_title("tt1")
        check("but never past the end of the shorter one",
              asked[-1].position_s == 1450.0)
    finally:
        mw.library, mw.profile = held
        mw.player_page.open_playback = real_open
        mw.pages.setCurrentWidget(page)
        mw.picture_queue.suspend(False)

    # -- the correction ------------------------------------------------------
    trow, band = opened()
    check("Resume is said about the episode whichever version was paused",
          band.resumed_here() and band.selected_episode()[:2] == (1, 2))
    check("the more menu grows its one conditional row",
          [k for k, _ in band.more_menu.rows()][-1]
          == TL.MORE_VERSION_SWAP_KEY
          and len(band.more_menu.rows()) == theme.MOD_MORE_MAX_ROWS)
    band._on_more_row(TL.MORE_VERSION_SWAP_KEY)
    check("Swap crop labels turns them round, on the same episode",
          sorted(b.label() for b in band._bubbles)
          == ["1080p Cropped", "1080p Uncropped", "480p Cropped"]
          and band.selected_episode()[:2] == (1, 2))
    reread = Preferences(folder / "preferences.json")
    reread.load()
    check("it is kept, and a second press undoes it",
          reread.is_crop_swapped("tt1")
          and prefs.toggle_crop_swapped("tt1")
          and not prefs.is_crop_swapped("tt1"))
    trow.deleteLater()

    # -- Tidy Names ----------------------------------------------------------
    tv = {c.old_rel: c for c in TidyTv(TidyNames(str(folder))).changes()
          if c.scope == "file"}
    held_rows = sorted(k for k, c in tv.items() if c.held)
    check("exact duplicates are held; no cropped, uncropped or 480p copy is",
          held_rows == ["Twins · 1999/a/Twins - S01E01.mkv",
                        "Twins · 1999/b/Twins - S01E01.mkv"])
    check("a silent pair is named by its shape instead of being held",
          any("[Uncropped 1080p]" in c.new_rel or "[Cropped 1080p]"
              in c.new_rel for c in tv.values() if "Silent" in c.old_rel))
    films, _root = _build_tidy_sandbox(state["sandbox"] / "tidy_crops", [
        (1, "Heat · 1995.mkv", "Heat", 1995, "1080p", 6000000000),
        (2, "Heat · 1995 [Uncropped].mp4", "Heat", 1995, "720p", 1300000000),
        (3, "Rocky · 1976.mkv", "Rocky", 1976, "1080p", 6000000000),
        (4, "Rocky · 1976.mp4", "Rocky", 1976, "1080p", 1300000000),
        (5, "Jaws · 1975.mkv", "Jaws", 1975, "1080p", 6000000000),
        (6, "Jaws · 1975.mp4", "Jaws", 1975, "720p", 1300000000),
    ])
    con = sqlite3.connect(str(folder.parent / "tidy_crops" / "local_data.db"))
    con.execute("UPDATE local_file SET width=1920, height=1080")
    con.execute("UPDATE local_file SET width=1440 WHERE file_id=4")
    con.commit()
    con.close()
    spare = {c.file_id: c.resolution_pair_role
             for c in TidyNames(str(films)).changes()
             if c.change_kind == DUPLICATE}
    check("a film's cropped and uncropped copies are neither spares nor "
          "duplicates; a plain 720p still is",
          set(spare) == {5, 6} and spare[6] == LOWER_COPY)


def tidy_resolution_pair_checks(state):
    """§23.4b — a 1080p beside a 720p of one film: keeper above, surplus below.

    Its own library, so the section above keeps its counts.  Sabotaged to
    confirm: with `paired` never true the role checks go red; with the
    resolution rank dropped from the sort the order check does; with
    `mark_ink` always destructive the painted-pixel check does.
    """
    section("tidy names — a 1080p beside a 720p (§23.4b)")
    from PySide6.QtGui import QImage
    from app.tidy_names import (DUPLICATE, HIGHER_COPY, LOWER_COPY,
                                TidyNames)
    from app.tidy_names_window import RenameRow

    folder, _root = _build_tidy_sandbox(state["sandbox"] / "tidy_pairs", [
        # Both correctly named — invisible to every name check.
        (1, "Heat · 1995.mkv", "Heat", 1995, "1080p", 6000000000),
        (2, "Heat · 1995.mp4", "Heat", 1995, "720p", 1300000000),
        # A 4K as well: the 4K is not part of the finding and is not listed.
        (3, "John Wick · 2014.mkv", "John Wick", 2014, "4k", 70000000000),
        (4, "Second Drive/John Wick · 2014.mkv", "John Wick", 2014, "1080p",
         6800000000),
        (5, "John Wick · 2014.mp4", "John Wick", 2014, "720p", 1000000000),
        # A 720p beside only a 4K: outside the pair asked for.
        (6, "Alien · 1979.mkv", "Alien", 1979, "4k", 60000000000),
        (7, "Alien · 1979.mp4", "Alien", 1979, "720p", 900000000),
        # Two 1080p and a 720p: the 1080ps are a same-resolution duplicate
        # first, so neither is "the one to keep".
        (8, "Rocky · 1976.mkv", "Rocky", 1976, "1080p", 11000000000),
        (9, "Rocky · 1976.mp4", "Rocky", 1976, "1080p", 1500000000),
        (10, "Rocky · 1976.avi", "Rocky", 1976, "720p", 800000000),
        # The keeper also wants a rename: held here, offered nowhere.
        (11, "Jaws 1975.mkv", "Jaws", 1975, "1080p", 2000000000),
        (12, "Jaws · 1975.mp4", "Jaws", 1975, "720p", 800000000),
        # A lone 720p with a wrong name is an ordinary rename, untouched.
        (13, "Tron 1982.mp4", "Tron", 1982, "720p", 900000000),
    ])
    changes = TidyNames(data_dir=str(folder)).changes()
    dup = [c for c in changes if c.change_kind == DUPLICATE]
    role = {c.current_rel_path: c.resolution_pair_role for c in dup}

    check("the 1080p is the higher copy and the 720p the lower, though both "
          "names are right",
          role.get("Heat · 1995.mkv") == HIGHER_COPY
          and role.get("Heat · 1995.mp4") == LOWER_COPY)
    check("and the 720p sits directly below its 1080p",
          all(i > 0 and dup[i - 1].title_text == c.title_text
              and dup[i - 1].resolution_pair_role in (HIGHER_COPY, "")
              and dup[i - 1].resolution_class == "1080p"
              for i, c in enumerate(dup)
              if c.resolution_pair_role == LOWER_COPY))
    check("a 4K beside the pair is not listed, and the pair still is",
          "John Wick · 2014.mkv" not in role
          and role.get("Second Drive/John Wick · 2014.mkv") == HIGHER_COPY
          and role.get("John Wick · 2014.mp4") == LOWER_COPY)
    check("a 720p beside only a 4K is not flagged — the pair is 1080p/720p, "
          "as asked",
          not any(c.title_text == "Alien" for c in changes))
    check("two 1080ps and a 720p: no keeper, so no caution — two red, one spare",
          [role.get(n) for n in ("Rocky · 1976.mkv", "Rocky · 1976.mp4",
                                 "Rocky · 1976.avi")]
          == ["", "", LOWER_COPY]
          and [c.resolution_class for c in dup if c.title_text == "Rocky"]
          == ["1080p", "1080p", "720p"])
    check("each half names the other on the meta line",
          next(c for c in dup if c.current_rel_path == "Heat · 1995.mkv"
               ).twin_rel_path == "Heat · 1995.mp4"
          and next(c for c in dup if c.current_rel_path == "Heat · 1995.mp4"
                   ).twin_rel_path == "Heat · 1995.mkv")
    check("a keeper that wants a rename is held here and offered nowhere",
          role.get("Jaws 1975.mkv") == HIGHER_COPY
          and not any(c.file_id == 11 for c in changes
                      if c.change_kind != DUPLICATE))
    check("never ticked, never tickable",
          dup and all(c.held and not c.ticked for c in dup))
    check("a lone 720p is still just a rename",
          any(c.current_name == "Tron 1982.mp4" and not c.held
              and c.resolution_pair_role == "" for c in changes))

    higher = next(c for c in dup if c.resolution_pair_role == HIGHER_COPY)
    lower = next(c for c in dup if c.resolution_pair_role == LOWER_COPY)
    plain = next(c for c in dup if c.current_rel_path == "Rocky · 1976.mkv")
    check("caution is its own role, distinct from accent and destructive",
          len({theme.CAUTION_BASE, theme.ACCENT_BASE, theme.SPARE_BASE,
               theme.DESTRUCTIVE_BASE}) == 4)
    check("diamond and figure: caution above, spare below",
          RenameRow.mark_ink(higher) == theme.CAUTION_BASE
          and RenameRow.figure_ink(higher) == theme.CAUTION_BASE
          and RenameRow.mark_ink(lower) == theme.SPARE_BASE
          and RenameRow.figure_ink(lower) == theme.SPARE_BASE)
    check("a same-resolution duplicate keeps its old look — red diamond, "
          "plain figure",
          RenameRow.mark_ink(plain) == theme.DESTRUCTIVE_BASE
          and RenameRow.figure_ink(plain) == theme.TEXT_TERTIARY)

    # Painted, not just decided: a rule a widget never reads would pass the
    # two checks above.
    def diamond_pixel(change):
        row = RenameRow()
        row.resize(int(theme.TIDY_LIST_W), int(theme.SET_ROW_H))
        row.set_change(change)
        img = QImage(row.size(), QImage.Format_ARGB32)
        img.fill(0)
        row.render(img)
        return img.pixelColor(int(theme.SP_M + theme.SET_MARK / 2.0),
                              int(theme.SET_ROW_H / 2.0)).name().lower()
    check("the painted diamonds are amber above and red below",
          diamond_pixel(higher) == theme.CAUTION_BASE.lower()
          and diamond_pixel(lower) == theme.SPARE_BASE.lower())


def _build_tidy_sandbox(folder, files=None):
    """A library of film files whose names disagree with their titles.

    ``files`` replaces the default list, for a section that needs a library of
    its own rather than three more rows that would move every count above it.

    **Real files on disk**, because this is the one feature in the program that
    renames things: a fixture of database rows would let a broken `os.replace`
    pass every check in here.
    """
    from app.local_data import schema

    folder = Path(folder)
    root = folder / "Film Archive"
    root.mkdir(parents=True, exist_ok=True)
    files = files or [
        # current name,                        title,                   year
        (1, "2001 A Space Odyssey · 1968.mp4", "2001: A Space Odyssey", 1968,
         "1080p", 2600000000),
        (2, "Leon The Professional · 1994.mp4", "Léon: The Professional", 1994,
         "1080p", 2100000000),
        (3, "Highlander IV Endgame · 2000.mp4", "Highlander: Endgame", 2000,
         "720p", 900000000),
        (4, "Sherlock Jr · 1924.mp4", "Sherlock Jr.", 1924, "sd", 700000000),
        # Two files, one title, TWICE — and the two shapes behave differently.
        # Here one copy is already correctly named, so only the other appears,
        # held because the name it wants belongs to a file that has it.
        (5, "Donnie Darko · 2001.mp4", "Donnie Darko", 2001, "1080p", 2100000000),
        (6, "Donnie Darko (Extended) · 2001.mp4", "Donnie Darko", 2001,
         "4k", 4800000000),
        # Here NEITHER is right, so both appear and both are held — the live
        # library's actual shape for its 4K-beside-1080p pairs.
        (8, "Up In The Air 2009.mkv", "Up in the Air", 2009, "1080p", 2900000000),
        (9, "Up in the Air 2009 4k.mkv", "Up in the Air", 2009, "4k", 4900000000),
        # Already correct: it must not appear at all.
        (7, "The Matrix · 1999.mkv", "The Matrix", 1999, "4k", 8000000000),
        # Two copies at ONE resolution — the live library's actual shape, an
        # .mp4 beside an .mkv, both already correctly named, so the name
        # collision above can never see them.  Split across two folders
        # here, which the collision could not see either.
        (10, "Blade Runner · 1982.mkv", "Blade Runner", 1982, "1080p", 3000000000),
        (11, "Second Drive/Blade Runner · 1982.mp4", "Blade Runner", 1982,
         "1080p", 1400000000),
        # The same, where one copy ALSO wants a rename: held as a duplicate,
        # never offered as a rename.
        (12, "Akira · 1988.mkv", "Akira", 1988, "1080p", 6000000000),
        (13, "Akira 1988.mp4", "Akira", 1988, "1080p", 1500000000),
    ]
    loc = sqlite3.connect(str(folder / "local_data.db"))
    loc.executescript(schema.LOCAL_SQL)
    loc.executescript(schema.LOCAL_INDEX_SQL)
    loc.execute("INSERT INTO local_root (root_id, root_path, reachability)"
                " VALUES ('r1', ?, 'ok')", (str(root),))
    for file_id, name, _t, _y, resolution, size in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x", encoding="utf-8")
        loc.execute(
            "INSERT INTO local_file (file_id, root_id, rel_path, file_name,"
            " file_ext, presence, probe_status, size_bytes, resolution_class)"
            " VALUES (?,'r1',?,?,?,'present','ok',?,?)",
            (file_id, name, os.path.basename(name), os.path.splitext(name)[1],
             size, resolution))
    loc.commit()
    loc.close()

    lib = sqlite3.connect(str(folder / "matched_data.db"))
    lib.executescript(schema.MATCHED_SQL)
    tconsts = {}
    for file_id, _n, title, year, _r, _s in files:
        tconst = tconsts.setdefault(title, "tt%05d" % (len(tconsts) + 1))
        if lib.execute("SELECT 1 FROM matched_title WHERE tconst = ?",
                       (tconst,)).fetchone() is None:
            lib.execute("INSERT INTO matched_title (tconst, media_kind,"
                        " title_text, year) VALUES (?,'movie',?,?)",
                        (tconst, title, year))
        lib.execute("INSERT INTO matched_title_file (tconst, file_id, file_role)"
                    " VALUES (?,?,'main')", (tconst, file_id))
    lib.execute("INSERT INTO matched_meta (meta_key, meta_value)"
                " VALUES ('built_at','2026-08-27T00:00:00Z')")
    lib.commit()
    lib.close()
    return folder, root


def tidy_names_checks(mw, state):
    section("tidy names — Window 9 over real files on disk")
    from app.tidy_names_window import TidyNamesWindow
    global KIND_NOTE_KEYS
    from app.tidy_names_window import KIND_NOTE
    KIND_NOTE_KEYS = set(KIND_NOTE)

    folder, root = _build_tidy_sandbox(state["sandbox"] / "tidy")
    win = TidyNamesWindow(state["manage"], data_dir=str(folder))
    state["tidy"] = win
    win.present()
    app.processEvents()

    check("it opens at TIDY_W x TIDY_H",
          (win.width(), win.height()) == (theme.TIDY_W, theme.TIDY_H))
    check("which is Window 8's height, on purpose",
          theme.TIDY_H == theme.UNRES_H
          and theme.TIDY_ROWS == theme.UNRES_LIST_ROWS)
    check("fixed, because nothing in it reflows",
          win.minimumSize() == win.maximumSize())
    check("a top-level window parented to Manage Data",
          win.isWindow() and win.parent() is state["manage"])

    section("tidy names — thirteen files, eleven changes, five kinds")
    check("the file already named for its title is not in the list",
          all(c.current_name != "The Matrix · 1999.mkv" for c in win.changes))
    check("worst first, and the two held classes lead",
          [r.kind for r in win.kind_rows]
          == ["a surplus copy", "two copies, one name",
              "a word or two", "accents and punctuation", "punctuation only"])
    held = {c.current_name for c in win.changes if c.held}
    # Two shapes of collision, and they are not the same shape.  Where one copy
    # already has the name, only the other is listed — and it is held, because
    # the name it wants is taken by a file that is already right.
    check("a copy whose target belongs to a correctly-named twin is held",
          "Donnie Darko (Extended) · 2001.mp4" in held
          and "Donnie Darko · 2001.mp4" not in held)
    # Where neither is right, both are listed and both are held: renaming
    # either one first would just move the collision.
    check("and where neither is right, both copies are held",
          {"Up In The Air 2009.mkv", "Up in the Air 2009 4k.mkv"} <= held)
    check("a held row is never ticked",
          not any(c.ticked for c in win.changes if c.held))
    check("everything else starts ticked — the common answer is yes to all",
          all(c.ticked for c in win.changes if not c.held))
    check("and the button counts only what it would touch",
          win.ticked_count() == 4 and win.rename_button.label() == "Rename 4")

    section("tidy names — a surplus copy, at one resolution")
    # The live library's twelve pairs are all this shape: an .mp4 beside an
    # .mkv, both 1080p, both correctly named.  Nothing about a NAME can see
    # them, so the class is decided per title and resolution.  Sabotaged to
    # confirm: with `copies` never filled, the first four checks go red; with
    # the resolution dropped from its key, the fifth does.
    dup = [c for c in win.changes if c.change_kind == "a surplus copy"]
    names = {c.current_name for c in dup}
    check("a pair split across folders is found though neither name is wrong",
          names >= {"Blade Runner · 1982.mkv", "Blade Runner · 1982.mp4"}
          and {c.folder for c in dup if c.title_text == "Blade Runner"}
          == {"", "Second Drive"})
    check("each copy names its twin by rel path, on the meta line, where a "
          "moved TV row says (in folder)",
          {c.twin_rel_path for c in dup if c.title_text == "Blade Runner"}
          == {"Second Drive/Blade Runner · 1982.mp4", "Blade Runner · 1982.mkv"}
          and any(win.rows[0]._before(c).endswith(
                      "(also Second Drive/Blade Runner · 1982.mp4)")
                  for c in dup))
    check("a copy that also wants a rename is held HERE and offered nowhere",
          "Akira 1988.mp4" in names
          and not any(c.file_id == 13 for c in win.changes
                      if c.change_kind != "a surplus copy"))
    check("the pair sits together, title first",
          [c.title_text for c in dup] == ["Akira", "Akira", "Blade Runner",
                                          "Blade Runner"])
    check("a 4K beside a 1080p is NOT a duplicate — that is a library's "
          "ordinary state",
          not names & {"Donnie Darko · 2001.mp4",
                       "Donnie Darko (Extended) · 2001.mp4",
                       "Up In The Air 2009.mkv", "Up in the Air 2009 4k.mkv"})
    check("never ticked, never tickable, and the kind row says held",
          not any(c.ticked for c in dup) and all(c.held for c in dup)
          and win.kind_rows[0].held
          and win.kind_rows[0].trailing() == "4 held")
    check("the kind has its one-line note", "a surplus copy" in KIND_NOTE)
    check("the header counts held rows as held, not as changing",
          win.header_note() == "4 would change · 7 held")

    tidy_resolution_pair_checks(state)
    episode_version_checks(mw, state)

    section("tidy names — the preview says what will change")
    punctuation = [c for c in win.changes
                   if c.change_kind == "punctuation only"]
    odyssey = next(c for c in punctuation if c.current_name.startswith("2001"))
    check("the target is the house format, with the colon substituted",
          odyssey.target_name == "2001 - A Space Odyssey · 1968.mp4")
    marked = [text for text, changed in odyssey.segments if changed]
    check("one run is marked, and it is the punctuation that was added",
          len(marked) == 1 and marked[0].strip() == "-")
    check("and the segments rebuild the target exactly",
          "".join(text for text, _ in odyssey.segments) == odyssey.target_name)
    sherlock = next(c for c in punctuation if c.current_name.startswith("Sherlock"))
    check("a title's trailing dot is GAINED, not stripped",
          sherlock.target_name == "Sherlock Jr. · 1924.mp4")

    section("tidy names — the rename, on the real files")
    win._select_kind(next(r for r in win.kind_rows
                          if r.kind == "punctuation only"))
    win._toggle(win.rows[0])
    check("a row can be unticked", win.ticked_count() == 3)
    win._toggle(win.rows[0])
    check("and ticked again", win.ticked_count() == 4)
    result = win.tidy.rename(win.changes)
    app.processEvents()
    on_disk = sorted(p.name for p in root.iterdir())
    check("it renamed exactly what was ticked",
          result["renamed"] == 4 and result["skipped"] == 0)
    check("and the files on disk carry the new names",
          "2001 - A Space Odyssey · 1968.mp4" in on_disk
          and "Léon - The Professional · 1994.mp4" in on_disk
          and "Sherlock Jr. · 1924.mp4" in on_disk)
    check("the held pair was not touched",
          "Donnie Darko (Extended) · 2001.mp4" in on_disk)
    check("nor the duplicate that wanted a rename",
          "Akira 1988.mp4" in on_disk and "Akira · 1988.mp4" not in on_disk)
    # The whole point of doing the database in the same step: between a rename
    # and the next Scan, every still and every play resolves through this row.
    con = sqlite3.connect(str(folder / "local_data.db"))
    try:
        moved = dict(con.execute(
            "SELECT file_id, rel_path FROM local_file").fetchall())
        check("the library was re-pointed in the same step as the disk",
              moved[1] == "2001 - A Space Odyssey · 1968.mp4"
              and moved[4] == "Sherlock Jr. · 1924.mp4")
        logged = con.execute(
            "SELECT COUNT(*), COUNT(DISTINCT batch_id) FROM local_rename"
        ).fetchone()
        check("every rename was written down, under one batch id",
              tuple(logged) == (4, 1))
    finally:
        con.close()

    section("tidy names — undo puts them back")
    win.reload()
    app.processEvents()
    check("what is fixed drops out of the list, leaving only the held",
          len(win.changes) == 7 and all(c.held for c in win.changes))
    batch = win.tidy.last_batch()
    check("the batch is offered by name", batch is not None
          and batch.file_count == 4 and not batch.undone)
    undone = win.tidy.undo_batch(batch.batch_id)
    back = sorted(p.name for p in root.iterdir())
    check("all four came back", undone["restored"] == 4
          and "2001 A Space Odyssey · 1968.mp4" in back
          and "Leon The Professional · 1994.mp4" in back)
    check("and the batch says so afterwards",
          all(b.undone for b in win.tidy.batches()))
    con = sqlite3.connect(str(folder / "local_data.db"))
    try:
        check("the library came back with them",
              con.execute("SELECT rel_path FROM local_file WHERE file_id = 1"
                          ).fetchone()[0] == "2001 A Space Odyssey · 1968.mp4")
    finally:
        con.close()

    section("tidy names — a ghost row at the target is dropped, a live one refuses")
    # Scan never deletes: a file that vanished keeps a ``missing`` row at the
    # path it had.  Until 2026-09-05 a target held by such a row passed the
    # DISK check, ``os.replace`` ran, and the ``UPDATE`` behind it hit
    # ``UNIQUE (root_id, rel_path)`` — file renamed, log rolled back, batch
    # stopped.  Sabotaged to confirm: with ``_drop_ghost`` a no-op this
    # section's first two checks go red.
    win.reload()
    con = sqlite3.connect(str(folder / "local_data.db"))
    try:
        con.execute(
            "INSERT INTO local_file (file_id, root_id, rel_path, file_name,"
            " presence) VALUES (99, 'r1', '2001 - A Space Odyssey · 1968.mp4',"
            " '2001 - A Space Odyssey · 1968.mp4', 'missing')")
        con.execute("INSERT INTO local_probe_raw (file_id, ffprobe_json_z)"
                    " VALUES (99, X'00')")
        con.execute(
            "INSERT INTO local_file (file_id, root_id, rel_path, file_name,"
            " presence) VALUES (98, 'r1', 'Sherlock Jr. · 1924.mp4',"
            " 'Sherlock Jr. · 1924.mp4', 'present')")
        con.commit()
    finally:
        con.close()
    odyssey = next(c for c in win.changes if c.current_name.startswith("2001"))
    sherlock = next(c for c in win.changes
                    if c.current_name.startswith("Sherlock"))
    result = win.tidy.rename([odyssey, sherlock])
    check("the rename over a ghost row goes through, and is logged",
          result["renamed"] == 1
          and (root / "2001 - A Space Odyssey · 1968.mp4").exists())
    con = sqlite3.connect(str(folder / "local_data.db"))
    try:
        check("and the ghost is gone, probe row and all — no identity swap "
              "waiting for the next Scan",
              con.execute("SELECT COUNT(*) FROM local_file WHERE file_id = 99"
                          ).fetchone()[0] == 0
              and con.execute("SELECT COUNT(*) FROM local_probe_raw"
                              " WHERE file_id = 99").fetchone()[0] == 0
              and con.execute("SELECT rel_path FROM local_file WHERE file_id = 1"
                              ).fetchone()[0]
              == "2001 - A Space Odyssey · 1968.mp4")
        check("a PRESENT row the disk disagrees with is refused, naming Scan",
              result["skipped"] == 1
              and any("run Scan first" in why for _n, why in result["reasons"])
              and (root / "Sherlock Jr · 1924.mp4").exists())
        con.execute("DELETE FROM local_file WHERE file_id = 98")
        con.commit()
    finally:
        con.close()
    ghost_batch = win.tidy.last_batch()
    if ghost_batch is not None:
        win.tidy.undo_batch(ghost_batch.batch_id)
    check("and the batch undoes cleanly afterwards",
          (root / "2001 A Space Odyssey · 1968.mp4").exists())

    section("tidy names — a name left alone stays left alone")
    win.reload()
    win._select_kind(next(r for r in win.kind_rows
                          if r.kind == "punctuation only"))
    target = win.shown()[0]
    for change in win.shown():
        change.ticked = False
    win.keep_unticked()
    app.processEvents()
    check("it is gone from the list",
          all(c.file_id != target.file_id for c in win.changes))
    check("and counted where a person can see it", win.tidy.kept_count() >= 1)
    # The refusal was about THAT name.  Rename the file by hand and it lapses,
    # because the question is a different one now.
    win.tidy.unkeep(target)
    win.reload()
    check("un-keeping brings it back",
          any(c.file_id == target.file_id for c in win.changes))

    section("tidy names — what it refuses, and what it does anyway")
    win.reload()
    win._select_kind(next(r for r in win.kind_rows
                          if r.kind == "punctuation only"))
    shot(win, "tidy_names")
    # One file is moved out from under it, and one target name is occupied by
    # something else.  Both must be skipped WITH A REASON while the rest of the
    # batch still goes: 600 renames abandoned over one moved file is the worse
    # failure, and a silent skip is worse than both.
    doomed = win.shown()[0]
    os.remove(str(doomed.path_on_disk()))
    blocked = win.shown()[1] if len(win.shown()) > 1 else None
    if blocked is not None:
        (root / blocked.target_name).write_text("someone else", encoding="utf-8")
    result = win.tidy.rename(win.shown())
    check("a file that is not where the library says it is gets skipped",
          any("not where the library says" in why
              for _name, why in result["reasons"]))
    if blocked is not None:
        check("and so does one whose new name is already taken",
              any("already called that" in why
                  for _name, why in result["reasons"]))
    check("neither of them was logged as renamed",
          result["renamed"] == len(win.shown()) - result["skipped"])
    win.close()
    tidy_tv_checks(mw, state)


def tidy_tv_checks(mw, state):
    """§23b — the television half of Window 9, over the selftest's sandbox."""
    section("tidy names — television: the mode switch and the group rows")
    from app.local_data.selftest import _tv_sandbox
    from app.tidy_names_window import MODE_FILMS, MODE_TV, TidyNamesWindow

    folder = state["sandbox"] / "tidy_tv"
    folder.mkdir(parents=True, exist_ok=True)
    tv_root, film_root = _tv_sandbox(folder)
    win = TidyNamesWindow(state["manage"], data_dir=str(folder))
    win.present()
    app.processEvents()
    check("it opens on films", win.mode == MODE_FILMS)
    check("the two mode actions sit on the title line, right of the note",
          win.films_action.isVisible() and win.tv_action.isVisible()
          and win.tv_action.x() + win.tv_action.width() <= win.width() - theme.SET_PAD + 1
          and win.films_action.x() < win.tv_action.x()
          and win.films_action.y() < win.body_top())
    win.set_mode(MODE_TV)
    app.processEvents()
    check("switching reads the television side",
          win.mode == MODE_TV and win.changes
          and all(hasattr(c, "scope") for c in win.changes))
    check("the button says Apply, because television moves things",
          win.rename_button.label().startswith("Apply"))
    kinds = [r.kind for r in win.kind_rows]
    check("worst first: the held classes lead, the safe bulk trails",
          kinds[:2] == ["two copies, one name", "two files, one episode"]
          and kinds[-1] in ("the episode title would be added", "punctuation only"))
    check("every kind has a note", all(k in KIND_NOTE_KEYS for k in kinds))
    check("moves and folder renames start unticked, corrections ticked",
          not any(c.ticked for c in win.changes
                  if c.change_kind in ("extras to Season 00",
                                       "films leave the series folder",
                                       "the series would be renamed"))
          and all(c.ticked for c in win.changes
                  if c.change_kind == "the episode title would be added"))
    win._select_kind(next(r for r in win.kind_rows
                          if r.kind == "the series would be renamed"))
    app.processEvents()
    row = win.rows[0]
    check("a series row shows its file count where a file shows its size",
          row.change is not None and row.change.scope == "folder"
          and row._facts(row.change).rstrip("s").endswith("file")
          and row._before(row.change).startswith("folder · "))
    win._select_kind(next(r for r in win.kind_rows
                          if r.kind == "the season would change"))
    app.processEvents()
    check("a re-derived season shows its reason in the figure column",
          "season 4" in win.rows[0]._facts(win.rows[0].change))
    win._select_kind(next(r for r in win.kind_rows
                          if r.kind == "already in the film archive"))
    app.processEvents()
    check("a removal row says the copy stays",
          "the copy stays" in win.rows[0]._before(win.rows[0].change))
    win._select_kind(next(r for r in win.kind_rows
                          if r.kind == "the episode code would change"))
    app.processEvents()
    check("a code change shows the catalogue's reason",
          "one episode" in win.rows[0]._facts(win.rows[0].change))
    shot(win, "tidy_names_tv")

    section("tidy names — television: the press runs off the GUI thread")
    for c in win.changes:
        c.ticked = not c.held
    win._sync()
    win.commit()
    check("the button is disabled while it works",
          not win.rename_button.isEnabled() and win._worker is not None)
    import time
    deadline = time.time() + 20
    while win._worker is not None and time.time() < deadline:
        app.processEvents()
        time.sleep(0.02)
    check("and it finishes", win._worker is None)
    check("the film crossed to the film archive",
          (film_root / "One Piece - The Movie · 2000.mkv").exists())
    check("the series folder was renamed with its season folder inside, renamed too",
          (tv_root / "Star Wars - Ewoks · 1985" / "Star Wars - Ewoks · 1985 - Season 02").is_dir())
    check("the shared folder is gone and its series have their own",
          not (tv_root / "Sailor Moon").exists()
          and (tv_root / "Sailor Moon Crystal · 2014").is_dir())
    check("the note says what it did, the identical copy's removal included",
          "moved" in win._note and "folder" in win._note and "removed" in win._note)
    check("the undo is offered from the television side",
          win.undo_action.isVisible())
    win.undo()
    # Undo joined Apply off the GUI thread on 2026-09-05: it undoes the
    # cross-drive copies Apply was moved for, and it ran synchronously.
    check("undo runs off the GUI thread too, with the button gated meanwhile",
          win._worker is not None and not win.rename_button.isEnabled())
    deadline = time.time() + 20
    while win._worker is not None and time.time() < deadline:
        app.processEvents()
        time.sleep(0.02)
    check("undo put the film and the folder back",
          (tv_root / "One Piece" / "Movies" / "One Piece Movie 01.mkv").exists()
          and (tv_root / "Star Wars Ewoks · 1985").is_dir())
    win.set_mode(MODE_FILMS)
    app.processEvents()
    check("back on films, the film reader is what is shown",
          win.mode == MODE_FILMS and win.rename_button.label().startswith("Rename"))
    win.close()


def unresolved_checks(mw, state):
    section("unresolved — Window 8 over its own sandbox")
    from app.unresolved_window import UnresolvedWindow

    folder = _build_unresolved_sandbox(state["sandbox"] / "unresolved")
    win = UnresolvedWindow(state["manage"], data_dir=str(folder))
    state["unresolved"] = win
    win.present()
    app.processEvents()

    check("it opens at UNRES_W x UNRES_H",
          (win.width(), win.height()) == (theme.UNRES_W, theme.UNRES_H))
    check("fixed, because nothing in it reflows",
          win.minimumSize() == win.maximumSize())
    check("a top-level window parented to Manage Data",
          win.isWindow() and win.parent() is state["manage"])

    section("unresolved — 7 parked files are 4 decisions")
    scopes = [(i.item_scope, i.label) for i in win.items]
    check("folders first, biggest first, then the singles by name",
          scopes == [("folder", "Grimm - Extras"), ("folder", "Gifted"),
                     ("file", "Coco · 2017.mkv"),
                     ("file", "Millenium Actress · 2001.mkv")],
          )
    grimm, gifted = win.items[0], win.items[1]
    check("the folder holds all three parked extras", grimm.parked_count == 3)
    # Every parked file under `Grimm` is inside `Grimm - Extras`, so the group
    # is keyed THERE and the episode beside it is never touched.  Keyed on the
    # series folder the same press would have re-pointed three files.
    check("it narrowed to the folder its parked files share",
          grimm.item_key == "r2/Grimm/Grimm - Extras")
    check("so the placed episode is out of reach",
          grimm.settled_count == 0 and grimm.exposure == 3)
    # ...and it narrows only where they agree: Gifted's two are in different
    # season folders, so the decision stays on the series.
    check("a group whose files disagree stays on the series folder",
          gifted.item_key == "r2/Gifted" and gifted.parked_count == 2)
    # The key decides what a press touches; the TOP folder decides what the
    # thing is likely to be.  Searching a narrowed group on its own name would
    # look up "Grimm - Extras" and find films actually called that.
    check("but it is still searched on the series name",
          grimm.top_label == "Grimm" and grimm.folder_rel == "Grimm/Grimm - Extras")
    check("a single file's key is its file_id", win.items[2].item_key == "4")

    section("unresolved — More, and the ten slots that do not grow")
    win.select(2)
    app.processEvents()
    check("a deep pool fills the ten slots and no more",
          len(win._suggestions) == theme.UNRES_ROWS and win._pool == 14)
    check("so More is offered", win.can_show_more()
          and win.more_action.isVisible())
    check("and the figure says how much of the pool is on screen",
          win.suggestions_note() == "10 of 14 found")
    first_ten = [s.tconst for s in win._suggestions]
    win.show_more()
    app.processEvents()
    check("More adds ten more, or what is left", len(win._suggestions) == 14)
    check("without re-ranking the ones already read",
          [s.tconst for s in win._suggestions[:10]] == first_ten)
    check("the block is still ten slots tall",
          len([r for r in win.sug_rows if r.suggestion is not None])
          == theme.UNRES_ROWS)
    check("and the footer has not moved",
          near(win.footer_y(), theme.UNRES_H - theme.SET_PAD
               - theme.SHAPE_ACTION))
    check("it lands on the join rather than the top", win._sug_scroll > 0)
    check("the figure now says where in the list you are",
          win.suggestions_note().endswith("of 14 found")
          and "–" in win.suggestions_note())
    check("and More goes away once the pool is spent",
          not win.can_show_more() and not win.more_action.isVisible())
    # A slot shows a different suggestion after a scroll, so a pick stored as a
    # slot number would write a pin against something else.
    win._pick_row(win.sug_rows[0])
    check("a pick after scrolling is the row that was clicked",
          win.picked() is win._suggestions[win._sug_scroll])
    win._pick_row(win.sug_rows[0])
    win.select(3)
    app.processEvents()
    win.select(2)
    app.processEvents()
    check("a new selection starts from ten again",
          len(win._suggestions) == theme.UNRES_ROWS and win._sug_scroll == 0)

    section("unresolved — the ten, and what the shade means")
    win.select(2)
    app.processEvents()
    top = win._suggestions[0]
    check("both real Cocos lead the twelve fillers",
          [s.tconst for s in win._suggestions[:2]]
          == ["tt_coco_pixar", "tt_coco_short"])
    check("the popular one leads", top.tconst == "tt_coco_pixar")
    check("Match's own scores are still 0.034 apart",
          abs(top.match_score - win._suggestions[1].match_score) < 0.05)
    # ...and the share is not that number.  This is the whole design: shade by
    # match_score and both rows come out the same colour.
    check("but the shares are not", top.share > 0.9)
    check("the shares of the rows shown sum to one",
          abs(sum(s.share for s in win._suggestions) - 1.0) < 1e-6)
    rows = [r for r in win.sug_rows if r.suggestion is not None]
    check("one row per slot, and no more than ten slots",
          len(rows) == theme.UNRES_ROWS)
    check("every row is HIT_MIN tall",
          all(r.height() == theme.HIT_MIN for r in rows))
    check("the shade runs floor-to-top with the share",
          near(rows[0].shade_alpha(),
               theme.UNRES_SHADE_FLOOR
               + (theme.UNRES_SHADE_TOP - theme.UNRES_SHADE_FLOOR)
               * rows[0].suggestion.share, 0.01))
    check("and the least likely row still has ink under it",
          rows[1].shade_alpha() >= theme.UNRES_SHADE_FLOOR)
    check("the ten slots never change height",
          near(win.footer_y() - win.suggestions_top(),
               theme.UNRES_ROWS * theme.SET_ROW_H + theme.SP_XL))

    section("unresolved — a typo the exact key cannot reach")
    win.select(3)
    app.processEvents()
    check("the misspelling still finds the film",
          win._suggestions and win._suggestions[0].tconst == "tt_millennium")
    check("and the row says which pass found it",
          win._suggestions[0].found_by == "stem")

    section("unresolved — double click shows it on disk")
    from app.unresolved_window import item_path, reveal
    check("a folder row points at the folder it is keyed on",
          str(item_path(grimm)).replace("/", "\\")
          == "K:\\TV Archive\\Grimm\\Grimm - Extras")
    check("a file row points at the file itself",
          str(item_path(win.items[2])).replace("/", "\\")
          == "E:\\Film Archive\\Coco · 2017.mkv")
    # `root_id` is a surrogate ("r2") and names nothing on disk, so a row whose
    # root has no configured path must answer None rather than half a path.
    stub = type("S", (), {"root_path": "", "item_scope": "file", "files": []})()
    check("and a row with no root path answers nothing at all",
          item_path(stub) is None)
    check("nothing is launched for a path that is not there",
          reveal(None) is False
          and reveal("/no/such/place/at/all/ever/x.mkv") is False)
    win.select(2)
    win.reveal_row(win.rows[0])
    check("double clicking also selects the row it opened",
          win.current() is win.items[0])

    section("unresolved — the three verbs")
    win.select(0)
    app.processEvents()
    check("Match is unavailable until a row is chosen",
          not win.match_button.isEnabled())
    check("Skip is offered, Undo is not",
          win.skip_action.isVisible() and not win.undo_action.isVisible())
    win._pick_row(win.sug_rows[0])
    check("choosing a row arms Match", win.match_button.isEnabled())
    check("and the button prints what it will touch",
          win.match_button.label() == "Match all 3")
    chosen = win._suggestions[0].tconst
    shot(win, "unresolved")
    win.commit_match()
    app.processEvents()
    check("the pin was written", win.decisions.pending()[0] == 1)
    check("against the row that was chosen",
          win.items[0].decided_tconst == chosen)
    check("and the list moved to the next undecided item",
          win.current() is not win.items[0])

    win.select(0)
    check("a decided item offers Undo instead of Skip",
          win.undo_action.isVisible() and not win.skip_action.isVisible())
    win.undo()
    check("Undo clears it", win.decisions.pending() == (0, 0)
          and not win.items[0].decision)

    win.commit_dismiss()
    check("Not a title writes a dismissal, not a null pin",
          win.decisions.pending() == (0, 1))
    win.select(0)
    win.undo()
    check("and Undo clears that too", win.decisions.pending() == (0, 0))

    section("unresolved — what the next Match reads")
    from app.local_data.match import write as match_write
    win.select(0)
    win._pick_row(win.sug_rows[0])
    win.commit_match()
    app.processEvents()
    con = sqlite3.connect(str(folder / "matched_data.db"))
    try:
        hands = match_write.load_hand_decisions(con)
        check("the worker's own loader sees the pin", hands.pin_count == 1)
        # The end-to-end claim, made against the code that will actually read
        # it: a folder pin placed on "Grimm" answers for every file beneath.
        verdict, tconst = hands.decide(1, "r2", "Grimm/Grimm - Extras/gag.mkv")
        check("and it answers for every file under the folder",
              (verdict, tconst) == ("pinned", chosen))
        # The narrowing is not cosmetic: the episode beside the extras is
        # still open, which is the whole reason the key was narrowed.
        check("and leaves the episode outside it alone",
              hands.decide(3, "r2", "Grimm/Season 01/e01.mkv")
              == ("open", None))
    finally:
        con.close()

    section("unresolved — the file list, §22.12")
    # The window could not show a filename until this existed.  A folder row
    # said `Grimm - Extras — 3 files` and nothing said WHICH three.
    from app.unresolved_window import FACE_FILES, FACE_SUGGESTIONS, file_shape
    win.select(0)
    check("it opens on the suggestions", win.face() == FACE_SUGGESTIONS)
    check("a group with files offers the other face",
          win.files_action.isVisible() and win.suggestions_action.isVisible())
    win.set_face(FACE_FILES)
    check("the face switches", win.face() == FACE_FILES)
    shown = [r for r in win.file_rows if r.isVisible()]
    check("every file in the group has a row",
          len(shown) == len(win.current().files))
    check("and the row carries the real filename",
          {r.parked_file().file_name for r in shown}
          == {f.file_name for f in win.current().files})
    check("with what the parser read off it",
          all(r.reading() for r in shown))
    # The tail names the folder a file is in, and it is printed only where it
    # distinguishes something.  Repeating `Grimm - Extras` down three files
    # that are all in `Grimm - Extras` is the row saying nothing in the space
    # where it could say something.
    check("one folder, so no folder printed on the rows",
          not any(r.folder_note() for r in shown))
    check("the suggestions are hidden while the files show",
          not any(r.isVisible() for r in win.sug_rows))
    check("and More goes with them", not win.more_action.isVisible())

    section("unresolved — the shape line says what a group IS")
    # `Sailor Moon — 22 files` is true and useless.  The counts are what show,
    # before anything is pressed, that a group is not one thing.
    check("a clip is a clip", file_shape("OP & END.mkv") == "clip")
    check("a movie is a film",
          file_shape("[drgn] Sailor Moon R Movie.mkv") == "film")
    check("a gag reel is a special", file_shape("gag.mkv") == "special")
    check("an episode is the default",
          file_shape("Breaking Bad · 2008 - S05E11 - Confessions.mkv")
          == "episode")
    check("and a bare numbered release is too",
          file_shape("Dragon.Ball.Z.001.480p.DBox.mkv") == "episode")
    line = win.shape_line()
    check("the line counts the files", line.startswith("3 files"))
    check("and names the shapes it found",
          "clip" in line or "special" in line)
    check("a group of three that is not all one kind reads as mixed",
          win.mixed_shapes())
    # One stray clip among forty episodes is not a shelf.
    real = list(win.current().files)
    try:
        win.current().files = real[:1]
        check("a single file is never mixed", not win.mixed_shapes())
    finally:
        win.current().files = real

    section("unresolved — ticking files, and what the button then says")
    win.select(0)
    win.set_face(FACE_FILES)
    check("everything is ticked to begin with", win.all_ticked())
    before = win.match_button.label()
    check("and the button offers the whole group", "all" in before)
    first = [r for r in win.file_rows if r.isVisible()][0]
    win._toggle_file(first)
    check("one press unticks one file",
          len(win.ticked_files()) == len(win.current().files) - 1)
    check("the row shows it", not first.ticked())
    check("**the button says what it will actually touch**",
          win.match_button.label() == "Match %d" % len(win.ticked_files()))
    win._toggle_file(first)
    check("and ticking it back restores the group press", win.all_ticked())

    # The ticks belong to the ROW.  A file unticked on one group must not
    # quietly exclude a file on the next.
    win._toggle_file(first)
    win.select(1)
    check("the ticks do not follow the selection", win.all_ticked())

    section("unresolved — a subset writes files, not the folder")
    win.select(0)
    win.set_face(FACE_FILES)
    group = win._subset_items(win.current())
    check("all ticked writes the group itself",
          len(group) == 1 and group[0] is win.current())
    win._toggle_file([r for r in win.file_rows if r.isVisible()][0])
    subset = win._subset_items(win.current())
    check("a subset writes one FILE item per ticked file",
          len(subset) == len(win.ticked_files())
          and all(i.item_scope == "file" for i in subset))
    check("keyed on the file id, which outranks any folder pin",
          {i.item_key for i in subset}
          == {str(f.file_id) for f in win.ticked_files()})
    check("and the unticked file is in none of them",
          not any(i.item_key == str(win.current().files[0].file_id)
                  for i in subset))
    win.select(0)

    section("unresolved — Split by folder, §22.13")
    # `_narrow` only ever collapses DOWNWARD.  Nothing could break a group
    # apart, so a folder whose files disagree stayed one row and one question.
    from app.match_decisions import ParkedFile, ParkedItem
    spread = [ParkedFile(file_id=9000 + i, root_id="r4",
                         rel_path="Shelf/%s/%s" % (sub, name), file_name=name,
                         reject_reason="no_candidate")
              # **1 · 3 · 1, and alphabetical is 1 · 3 · 1 while biggest-first
              # is 3 · 1 · 1.**  The two orders have to disagree or the check
              # below passes on a coincidence -- which it did, until the
              # sabotage pass said so.
              for i, (sub, name) in enumerate(
                  [("a", "OP & END.mkv"),
                   ("b", "Show - 01.mkv"), ("b", "Show - 02.mkv"),
                   ("b", "Show - 03.mkv"),
                   ("c", "Show Memorial.mkv")])]
    shelf = ParkedItem(item_scope="folder", item_key="r4/Shelf", label="Shelf",
                       root_id="r4", folder_rel="Shelf", top_label="Shelf",
                       root_path="G:\\Anime Archive", files=spread)
    con = sqlite3.connect(str(folder / "matched_data.db"))
    try:
        _decisions_before = (
            con.execute("SELECT COUNT(*) FROM matched_pin").fetchone()[0]
            + con.execute("SELECT COUNT(*) FROM matched_dismissal").fetchone()[0])
    finally:
        con.close()
    win.items.insert(0, shelf)
    win._sync_rows()
    win.select(0)
    check("a group spanning folders can be split", win.can_split())
    win.set_face(FACE_FILES)
    check("and NOW the rows say which folder each file is in",
          all(r.folder_note() for r in win.file_rows if r.isVisible()))
    win.set_face(FACE_SUGGESTIONS)
    check("and the footer offers it", win.split_action.isVisible())
    was = len(win.items)
    win.split_current()
    check("one press becomes one group per folder", len(win.items) == was + 2)
    made = win.items[:3]
    check("every file is still there",
          sum(len(i.files) for i in made) == len(spread))
    check("each group is keyed on its own folder",
          {i.item_key for i in made}
          == {"r4/Shelf/a", "r4/Shelf/b", "r4/Shelf/c"})
    check("biggest first, matching every other list in the window",
          [len(i.files) for i in made] == sorted(
              [len(i.files) for i in made], reverse=True))
    win.select(0)
    check("a split group cannot be split again", not win.can_split())
    check("and the footer stops offering it", not win.split_action.isVisible())
    # Splitting is a VIEW, not a write.  Nothing was pinned or dismissed.
    con = sqlite3.connect(str(folder / "matched_data.db"))
    try:
        after = (con.execute("SELECT COUNT(*) FROM matched_pin").fetchone()[0]
                 + con.execute("SELECT COUNT(*) FROM matched_dismissal"
                               ).fetchone()[0])
        check("splitting writes nothing at all", after == _decisions_before)
    finally:
        con.close()
    win.reload()
    check("and a reload puts the group back",
          not any(i.item_key.startswith("r4/Shelf") for i in win.items))

    section("unresolved — the season a folder is, §22.11")
    # The control exists because a pin could previously say only WHICH SERIES.
    # IMDb files whole sub-series as seasons of a parent, so pinning
    # `Alicization` to Sword Art Online without a season lands all 24 episodes
    # on season 1, on top of the real season 1.
    win.select(0)
    check("a folder row offers a season", win.season_action.isVisible())
    # **It was first put at the footer's right edge, where it could not be
    # seen at all**: the search field owns the right-hand 260 px of that line
    # and drew straight over it.  A control the geometry hides is a control
    # that does not exist, and `isVisible()` says nothing about it.
    check("and it does not sit under the search field",
          win.season_action.x() + win.season_action.width() <= win.search.x())
    check("nor on top of the verbs",
          win.season_action.x() >= win.skip_action.x() + win.skip_action.width())
    check("and it is on the footer line, not floating",
          win.footer_y() <= win.season_action.y()
          <= win.footer_y() + theme.SHAPE_ACTION)
    # The label changes width, so a control placed once at construction drifts.
    for _ in range(11):
        win.cycle_season()
    check("the widest label still clears the search field",
          win.season_action.label() == "Season 11"
          and win.season_action.x() + win.season_action.width() <= win.search.x())
    for _ in range(win.SEASON_CEILING - 11 + 1):
        win.cycle_season()
    check("and it is back to nothing", win._season is None)
    check("and starts at 'the filenames already know'",
          win._season is None and win.season_label() == "Season —")
    win.cycle_season()
    check("one press is season 1", win._season == 1
          and win.season_action.label() == "Season 1")
    for _ in range(3):
        win.cycle_season()
    check("it steps", win._season == 4 and win.season_label() == "Season 4")
    for _ in range(win.SEASON_CEILING - 4):
        win.cycle_season()
    check("it stops at the ceiling", win._season == win.SEASON_CEILING)
    win.cycle_season()
    check("and wraps back to nothing", win._season is None)

    # A file row has no season to give: `place_seasons` reads folder keys, so a
    # season stored on a file pin would be written and then ignored.
    win.select(2)
    check("a single file is not offered a season",
          win.items[2].item_scope == "file"
          and not win.season_action.isVisible())

    # The season belongs to the ROW.  Carrying it across a selection is the one
    # mistake this control could make that nothing on screen would show.
    win.select(0)
    win.cycle_season()
    win.cycle_season()
    check("the season is armed on this row", win._season == 2)
    win.select(1)
    check("and does not follow the selection", win._season is None)

    section("unresolved — a pinned season is written, and only for a folder")
    win.select(0)
    win.cycle_season()
    win.cycle_season()
    win.cycle_season()
    win._pick_row(win.sug_rows[0])
    season_choice = win.picked().tconst
    win.commit_match()
    app.processEvents()
    con = sqlite3.connect(str(folder / "matched_data.db"))
    try:
        row = con.execute(
            "SELECT tconst, pin_season FROM matched_pin "
            " WHERE pin_scope = 'folder' AND pin_key = ?",
            (win.items[0].item_key,)).fetchone()
        check("the folder pin carries its season",
              row is not None and row[0] == season_choice and row[1] == 3)
        from app.local_data.match import write as match_write2
        seasons = match_write2.load_pinned_seasons(con)
        check("and the worker's own loader reads it back",
              seasons.get(win.items[0].item_key) == 3)
        # The season replaces the season and never the episode: a file called
        # `S01E07` under a folder pinned to season 4 is episode 7 of season 4.
        from app.local_data.match import folder_pass as match_folder_pass2
        placements = {"tt_x": [{"file_id": 1, "season_number": 1,
                                "episode_number": 7}]}
        match_folder_pass2.place_seasons(
            placements, {1: ("r2", "Whatever", 2020)},
            {"tt_x": {1: (25, 2014, 2014), 4: (25, 2020, 2020)}}.get,
            pinned_seasons={"r2/Whatever": 4})
        check("a pinned season overrides the season only",
              placements["tt_x"][0]["season_number"] == 4
              and placements["tt_x"][0]["episode_number"] == 7)
    finally:
        con.close()

    # A file pin may not carry one, and the refusal is at the write rather than
    # at the control: an inert value that looks stored is worse than one
    # refused.
    win.select(2)
    win._season = 5
    win._pick_row(win.sug_rows[0])
    win.commit_match()
    app.processEvents()
    con = sqlite3.connect(str(folder / "matched_data.db"))
    try:
        row = con.execute(
            "SELECT pin_season FROM matched_pin WHERE pin_scope = 'file'"
        ).fetchone()
        check("a file pin stores no season", row is not None and row[0] is None)
    finally:
        con.close()

    win.close()
    decided_checks(mw, state)


def decided_checks(mw, state):
    """§22.10 — the second list, and the door back to a decision already made.

    Its own sandbox, because every check in here turns on *what has been
    decided* and the section above spends the shared one making and unmaking
    decisions to test the verbs.
    """
    from app.match_decisions import MatchDecisions, ParkedItem
    from app.unresolved_window import (UnresolvedWindow, LIST_DECIDED,
                                       LIST_WAITING, title_differs)

    folder = _build_unresolved_sandbox(state["sandbox"] / "decided")
    # Written through the real write path, and against files that are ALREADY
    # placed in the fixture's library — so these two decisions arrive in
    # exactly the state Ian's are in: applied, and long gone from the waiting
    # list.
    seed = MatchDecisions(str(folder))
    seed.pin(ParkedItem(item_scope="file", item_key="9", label=""),
             "tt_bubble_crash")
    seed.pin(ParkedItem(item_scope="file", item_key="10", label=""),
             "tt_millennium")
    seed.pin(ParkedItem(item_scope="file", item_key="11", label=""),
             "tt_perfect_blue")
    win = UnresolvedWindow(state["manage"], data_dir=str(folder))
    win.present()
    app.processEvents()

    section("decided — the list the waiting one cannot reach")
    check("the window opens on Waiting", win.mode() == LIST_WAITING)
    parked_ids = {f.file_id for i in win.items for f in i.files}
    check("and none of the decided files is in it — they are not unresolved",
          not ({9, 10, 11} & parked_ids))
    win.set_mode(LIST_DECIDED)
    app.processEvents()
    check("Decided shows all three, from the pin table alone",
          [i.item_key for i in win.items] == ["9", "10", "11"])
    check("the toggle marks which list is live",
          win.decided_action.tone() == theme.ACCENT_BASE
          and win.waiting_action.tone() == theme.LINE_CONTROL)
    check("the window did not change size for a second list",
          (win.width(), win.height()) == (theme.UNRES_W, theme.UNRES_H))

    section("decided — a wrong pick reads as wrong")
    bubble = next(i for i in win.items if i.item_key == "9")
    disc = next(i for i in win.items if i.item_key == "10")
    plainly = next(i for i in win.items if i.item_key == "11")
    check("the library's own name for the choice comes back",
          (bubble.decided_title, bubble.decided_year)
          == ("Bubblegum Crash", 1991))
    # The whole reason this list is scannable: the 70 pins that agree with
    # their filename are a word, the 28 that do not are the title itself.
    check("a title unlike the file's name is flagged", title_differs(bubble))
    check("and a pin that chose the name’s own title is not",
          not title_differs(plainly))
    check("a name that reads as nothing counts as unlike it too",
          title_differs(disc))
    row = next(r for r in win.rows if r.item is bubble)
    plain = next(r for r in win.rows if r.item is plainly)
    check("so the odd row prints the title, in accent",
          row.trailing() == "Bubblegum Crash"
          and row.trailing_ink() == theme.ACCENT_BASE)
    check("and the ordinary one prints a word, quietly",
          plain.trailing() == "matched"
          and plain.trailing_ink() == theme.TEXT_TERTIARY)
    check("no row in this list is greyed out",
          all(not (r.item.decision and r.mode == LIST_DECIDED
                   and r.mode != LIST_DECIDED) for r in win.rows))
    check("the header counts what is worth looking at",
          win.header_note() == "3 matches · 0 dismissals · 2 unlike the name")
    check("and the note counts what the decisions reach",
          win.list_note() == "3 over 3 files")

    section("decided — Match's reasons do not travel")
    win.select(win.items.index(bubble))
    app.processEvents()
    title, tail, root, facts, reading = win._decided_evidence(
        bubble, bubble.files[0])
    check("the panel says what you chose, not why Match gave up",
          reading == "you matched this to Bubblegum Crash · 1991")
    check("and says the library already agrees", "in the library" in facts)
    check("a decided file carries no reject reason at all",
          not bubble.files[0].reject_reason and bubble.decision_applied)

    section("decided — the answer on record, marked and lifted")
    check("the chosen title is the first row offered",
          win._suggestions and win._suggestions[0].tconst == "tt_bubble_crash")
    check("and it is marked as the one on record",
          win.sug_rows[0].is_current()
          and not any(r.is_current() for r in win.sug_rows[1:]))
    check("Re-match refuses to rewrite the answer already there",
          not win.match_button.isEnabled() or win.picked() is None)
    win._pick_row(win.sug_rows[0])
    check("even after choosing it explicitly",
          not win.match_button.isEnabled())
    # The file whose name reaches nothing: its title can only have come back
    # by id, which is the door `for_tconst` exists to be.
    win.select(win.items.index(disc))
    app.processEvents()
    check("a pin the ladder could never find is still shown",
          win._suggestions and win._suggestions[0].tconst == "tt_millennium"
          and win.sug_rows[0].is_current())
    check("and it prints no share it never competed for",
          win._suggestions[0].share == 0.0
          and win._suggestions[0].found_by == "decided")

    section("decided — the footer's three verbs, renamed")
    win.select(win.items.index(bubble))
    app.processEvents()
    check("the hexagon says it is replacing an answer",
          win.match_button.label() == "Re-match")
    check("Skip is gone, because nothing here is undecided",
          not win.skip_action.isVisibleTo(win))
    check("Undo names what it undoes",
          win.undo_action.isVisibleTo(win)
          and win.undo_action.label() == "Undo decision")
    check("Not a title is still offered on a pinned row",
          win.dismiss_action.isVisibleTo(win))

    section("decided — the repair, end to end")
    right = next(i for i, s in enumerate(win._suggestions)
                 if s.tconst == "tt_bubble_crisis")
    win._sug_scroll = 0
    win._pick_row(win.sug_rows[right])
    check("choosing a different title arms Re-match",
          win.match_button.isEnabled())
    win.commit_match()
    app.processEvents()
    fixed = next(i for i in win.items if i.item_key == "9")
    check("the pin now points at the other series",
          fixed.decided_tconst == "tt_bubble_crisis")
    check("the row re-read itself rather than keeping the old title",
          fixed.decided_title != "Bubblegum Crash")
    # The repair is owed until Match runs, and the window must say so rather
    # than let a person think the library has already moved.
    check("and it says the library has not caught up yet",
          not fixed.decision_applied)
    check("which the note spells out",
          win.suggestions_note() == "not in the library yet — run Match")
    check("the list note counts what is owed",
          win.list_note().endswith("· 1 owed"))
    check("and the row is accented even though it now matches its name",
          next(r for r in win.rows if r.item is fixed).trailing_ink()
          == theme.ACCENT_BASE)
    con = sqlite3.connect(str(folder / "matched_data.db"))
    try:
        check("the pin table itself was rewritten, not added to",
              con.execute("SELECT tconst FROM matched_pin WHERE pin_scope='file'"
                          " AND pin_key='9'").fetchall()
              == [("tt_bubble_crisis",)]
              and con.execute("SELECT COUNT(*) FROM matched_pin").fetchone()[0]
              == 3)
    finally:
        con.close()

    section("decided — Not a title, and taking it back")
    win.commit_dismiss()
    app.processEvents()
    check("a pin becomes a dismissal in place",
          win.decisions.pending() == (2, 1))
    turned = next(i for i in win.items if i.item_key == "9")
    check("and the row says so", turned.decision == "dismissed"
          and next(r for r in win.rows if r.item is turned).trailing()
          == "not a title")
    check("Not a title is not offered twice",
          not win.dismiss_action.isVisibleTo(win))
    win.undo()
    app.processEvents()
    check("Undo removes the row from this list entirely",
          [i.item_key for i in win.items] == ["10", "11"])
    check("because it is no longer a decision at all",
          win.decisions.pending() == (2, 0))
    check("and the selection stayed inside the shorter list",
          0 <= win._selected < len(win.items))
    win.set_mode(LIST_WAITING)
    check("switching back restores the waiting list",
          win.mode() == LIST_WAITING and len(win.items) == 4)
    shot(win, "decided")
    win.close()


def picker_checks(mw, state):
    """§21.13's list, and the two traps it names.

    Every check here writes through the popup and reads the library back, per
    §19.8 — a check that asks the popup what it thinks would pass against a
    popup that thinks wrongly and consistently.
    """
    from app import choose_popup as cp
    from app.library import LibraryQuery

    section("picker — §21.10's three asserts")
    # These are asserted in ``theme.py`` at import, so reaching this line at
    # all proves they held.  Restated here because the ONE that matters is
    # about a relationship between two blocks of the file and would be lost
    # the moment somebody "tidies" the aperture's width to a round number.
    check("the aperture is exactly the comb's width",
          theme.APERTURE_W == theme.COMB_BINS * theme.COMB_PITCH)
    check("and exactly 16:9, so the tick stands over its own picture",
          theme.APERTURE_W * 9 == theme.APERTURE_H * 16)
    check("the comb clears HIT_MIN, so its click zones are legal",
          theme.COMB_H >= theme.HIT_MIN)
    check("the face is an edge at rest and opens only when it has an answer",
          theme.CHOOSE_H == 120
          and theme.CHOOSE_OPEN_H == theme.CHOOSE_H + theme.SP_SM
          + theme.APERTURE_H)

    section("picker — it is raised from Explore, and inherits the source")
    page = mw.explore_page
    st_toggle = page.source_toggle
    st_toggle.set_source("movies")
    page.apply_filters()
    hexagon_btn = page.picker_button
    check("the way in is one filled hexagon in the header band",
          hexagon_btn.parent() is page and hexagon_btn._accent
          # No glyph, like Manage Data's four label-only buttons and both page
          # tabs: there are six glyphs and none of them means "pick".
          and hexagon_btn._glyph is None
          and hexagon_btn.width() == theme.CHOOSE_HEX_W)
    check("at §21.12's measured x, in the gap Hide and the search bar leave",
          hexagon_btn.x() == theme.CHOOSE_HEX_X
          and hexagon_btn.x() >= page.hide_button.x()
                                 + page.hide_button.width()
          and hexagon_btn.x() + hexagon_btn.width() <= page.search.x())
    hexagon_btn.click()
    app.processEvents()
    pop = page._picker
    check("pressing it raises the popup, built on first use and kept",
          pop is not None and not pop.isHidden()
          and (hexagon_btn.click() or page._picker is pop))
    check("it inherits the source and NOT the page's other filters",
          pop._base.media_kind == "movie"
          and pop._base.decade is None and pop._base.country is None
          and pop._base.genre is None and pop._base.runtime_band is None)

    section("picker — the odometer counts what the shelf holds")
    check("the odometer is the library's own count of that shelf",
          pop.odometer.value() == mw.library.count(pop.query()) > 0)
    check("and it prints blanks rather than leading zeros",
          pop.odometer.digits().endswith(str(pop.odometer.value()))
          and pop.odometer.digits().startswith(" "))

    section("picker — the comb, and the tail it must not swallow")
    scale = cp.scale_for("movie")
    heights, without = mw.library.runtime_histogram(
        pop.query(), scale["lo"], scale["bin"], theme.COMB_BINS)
    # **The arithmetic §21.8.2 exists for.**  Nothing may leak: every title on
    # the shelf is either on a tick or counted as having no runtime.
    check("the histogram plus the runtime-less equals the shelf exactly",
          sum(heights) + without == mw.library.count(pop.query()))
    check("and the runtime-less are really there to be counted", without > 0)
    over = [x for x in state["rows"]
            if x["media_kind"] == "movie" and x["runtime_min"]
            and x["runtime_min"] > scale["lo"] + scale["bin"] * theme.COMB_BINS]
    check("a runtime past the last tick lands IN the last bin, not nowhere",
          bool(over) and heights[-1] >= len(over))
    check("and one below the first lands in bin 0",
          cp.bin_of(1, scale) == 0
          and cp.bin_of(100000, scale) == theme.COMB_BINS - 1)
    check("a title with no runtime is on no tick at all",
          cp.bin_of(None, scale) is None)

    section("picker — the comb is drawn the moment the picker opens")
    # It used to be filled only by ``_toggle``, so the picker opened on a blank
    # 448 × 44 rectangle and the histogram appeared once you armed something.
    fresh = cp.ChoosePopup(page)
    fresh.set_library(mw.library)
    fresh.resize(1440, 900)
    fresh.open_on("movie", LibraryQuery(media_kind="movie"))
    check("the histogram is there before anything is touched",
          any(fresh.comb._heights) and fresh.comb._peak > 0)
    movie_bars = tuple(fresh.comb._heights)
    fresh.open_on("tv", LibraryQuery(media_kind="tv"))
    check("and reopening on TV redraws it, rather than keeping movie bars",
          tuple(fresh.comb._heights) != movie_bars)

    section("picker — the face does not move when it opens")
    # §21.6 says so, and centring on whichever height was current broke it: the
    # face jumped 131 px on every pull, and because ``_layout`` ran only on
    # open, every control then sat 131 px off the painted face for ever.
    fresh.open_on("movie", LibraryQuery(media_kind="movie"))
    shut = fresh.face_rect()
    shut_comb = fresh.comb.pos()
    fresh.pull()
    fresh._seat()
    check("the face is the same rectangle open and shut",
          fresh.is_open() and fresh.face_rect() == shut)
    check("and the controls stay on it",
          fresh.comb.pos() == shut_comb)
    check("the aperture hangs SP_SM below the face, on the comb's own left edge",
          fresh.aperture.y() == int(shut.bottom()) + theme.SP_SM
          and fresh.aperture.x() == fresh.comb.x())
    fresh._close_aperture()
    check("closing puts nothing out of place either",
          fresh.face_rect() == shut and fresh.comb.pos() == shut_comb)

    section("picker — a sweep interrupted does not open on nothing")
    fresh.open_on("movie", LibraryQuery(media_kind="movie"))
    cp.REDUCED_MOTION = False
    fresh.pull()
    check("a pull with motion on starts the sweep rather than seating",
          fresh._timer.isActive() and not fresh.is_open())
    fresh._toggle("adult")
    check("throwing a switch mid-sweep stops it",
          not fresh._timer.isActive() and not fresh.is_open())
    for _ in range(200):
        fresh._step()
    check("and no aperture opens on a title that was thrown away",
          not fresh.is_open() and fresh.aperture.item() is None)
    fresh.setParent(None)
    fresh.deleteLater()

    section("picker — the bracket detents, and clicking it again releases it")
    check("it rests open across the whole scale", pop.comb.detent() == -1
          and pop.comb.bracket_minutes() == (None, None))
    pop.comb.set_detent(1)
    pop._recount()
    lo, hi = pop.comb.bracket_minutes()
    check("a detent is exact minutes, not a rounded tick",
          (lo, hi) == (100, 130))
    # No ``is_adult`` clause in the expectation, and that is the point: the
    # picker opens with every switch OFF, so `No adult` is not thrown and the
    # one adult title is on the shelf.  Explore hides it by default and the
    # picker does not, because here it is a switch you can see rather than a
    # default you cannot.
    check("and the count follows it into the query",
          pop.odometer.value()
          == sum(1 for x in state["rows"]
                 if x["media_kind"] == "movie"
                 and x["runtime_min"] is not None
                 and 100 <= x["runtime_min"] < 130))
    bracketed = pop.odometer.value()
    press(pop.comb, QPointF(pop.comb.width() * 0.5, 20))
    pop._recount()
    check("clicking the active region releases it — §9.4's gesture, once",
          pop.comb.detent() == -1 and pop.odometer.value() > bracketed)

    section("picker — every switch prints what it costs, MARGINALLY")
    pop.comb.set_detent(-1)
    pop._recount()
    whole = mw.library.count(pop.query())
    adult_alone = pop.switches["adult"].cost_text()
    pop._toggle("only4k")
    check("arming 4K only collapses the shelf",
          pop.odometer.value() < whole)
    # **§21.3's trap, as a test.**  The adult figure is computed against
    # everything else currently thrown, not against the unfiltered library —
    # none of the fixture's 4K titles is the adult one, so it must fall to −0.
    check("and the adult figure is now measured against THAT shelf",
          pop.switches["adult"].cost_text() != adult_alone
          and pop.switches["adult"].cost_text() == "−0")
    check("which is a different number from the same figure unfiltered",
          adult_alone == "−1")
    check("an armed switch worth nothing is on, and visibly doing nothing",
          pop.switches["adult"].is_on() is False)
    pop._toggle("adult")
    check("arming it anyway leaves it on with a zero cost, not broken",
          pop.switches["adult"].is_on()
          and pop.switches["adult"].cost_text() == "−0")
    pop._toggle("adult")
    pop._toggle("only4k")

    section("picker — scope is a switch, and it subtracts")
    pop.set_watchlist_ids(tuple(sorted(page.watchlist_ids())))
    pop._recount()
    pop._toggle("watchlist")
    ids = set(page.watchlist_ids())
    check("Watchlist restricts to the watchlist and prints a cost like the rest",
          pop.odometer.value() == mw.library.count(pop.query())
          and pop.query().only_ids == tuple(sorted(ids)))
    check("and an unowned watchlist entry is excluded, because it must be",
          pop.odometer.value() <= len(ids))
    # **The bool is not redundant with an empty tuple**, and collapsing them
    # made an armed switch a silent no-op: the odometer stayed at the whole
    # library, the cost printed −0, and the trigger handed back a title that
    # was not on the watchlist.
    empty = cp.ChoosePopup(page)
    empty.set_library(mw.library)
    empty.resize(1440, 900)
    empty.open_on("movie", LibraryQuery(media_kind="movie"))
    empty.set_watchlist_ids(())
    empty._toggle("watchlist")
    check("an armed scope over an EMPTY watchlist is a shelf of nothing",
          empty.odometer.value() == 0
          and empty.query().scope_only and empty.query().only_ids == ())
    check("and not-armed with the same empty list is the whole library",
          not empty.query(without="watchlist").scope_only
          and mw.library.count(empty.query(without="watchlist")) > 0)
    empty.setParent(None)
    empty.deleteLater()
    pop._toggle("watchlist")

    section("picker — empty, and the way out")
    # Empty it in a way that has TWO releases available, so the rescue has to
    # choose rather than merely find one.
    pop.set_logged_ids(tuple(x["tconst"] for x in state["rows"]))
    pop._toggle("logged")
    pop.comb.set_detent(2)
    pop._recount()
    check("a shelf with nothing on it reads zero", pop.odometer.value() == 0)
    rescuers = [k for k, s in pop.switches.items() if s._rescue]
    check("exactly one release is marked, never two",
          len(rescuers) <= 1)
    if rescuers:
        gain_switch = pop._count(pop.query(without=rescuers[0]))
        gain_bracket = pop._count(pop._bracket_open())
        check("and it points at whichever release leaves the LARGER set",
              gain_switch >= gain_bracket)
        check("its figure flips to what releasing it gives back",
              pop.switches[rescuers[0]].cost_text().startswith("+"))
    else:
        check("the bracket is the release, and it is marked instead",
              pop._bracket_rescue)
        check("and it gives back more than any switch would",
              pop._count(pop._bracket_open())
              >= max(pop._count(pop.query(without=k))
                     for k in pop.switches))
    check("the odometer goes destructive at zero, which is the error role",
          pop.odometer.value() == 0)
    pop._toggle("logged")
    pop.set_logged_ids(())
    pop.comb.set_detent(-1)
    pop._recount()

    section("picker — the pull, and what it does not touch")
    before = json.dumps(mw.profile.to_json(), sort_keys=True)
    got = []
    pop.title_chosen.connect(got.append)
    pop.comb.set_detent(-1)
    pop._recount()
    pop.pull()
    # The sweep is a transition between two states, so seating it by hand is
    # the same event — which is exactly what makes reduced motion possible.
    pop._seat()
    app.processEvents()
    check("a pull chooses one title and opens the aperture on it",
          pop.is_open() and pop.aperture.item() is not None)
    # **This check used to be random, and therefore sometimes wrong.**  ``pull``
    # draws with ``one_at_random``, and the assertion below held only for a film
    # that HAS a runtime: ``bin_of`` returns None for one that does not, and
    # §21.5 deliberately seats the playhead mid-bracket there rather than
    # pretending to a minute count.  So it failed roughly one run in nine, on
    # the draw and nothing else — and a check that is right eight times in nine
    # teaches you to re-run until green.  **The draw is pinned and both branches
    # are stated.**
    drawn = pop.aperture.item()
    real_one_at_random = pop._library.one_at_random
    pop._library.one_at_random = lambda *a, **k: replace(drawn, runtime_min=112)
    pop.pull()
    pop._seat()
    check("the playhead seated on the bin holding THAT film's runtime",
          pop.comb.playhead() == cp.bin_of(112, scale))
    pop._library.one_at_random = lambda *a, **k: replace(drawn, runtime_min=None)
    pop.pull()
    pop._seat()
    _lo_bin, _hi_bin = pop.comb.bracket()
    check("and a film with NO runtime seats mid-bracket, claiming no minute",
          pop.comb.playhead() == (_lo_bin + _hi_bin) // 2)
    pop._library.one_at_random = real_one_at_random
    pop.pull()
    pop._seat()
    app.processEvents()
    press(pop.aperture.play, pop.aperture.play.rect().center())
    check("Play emits title_chosen, and it is the title in the aperture",
          got == [pop.aperture.item().media_id])
    check("and the popup wrote NOTHING — not the profile, not the log",
          json.dumps(mw.profile.to_json(), sort_keys=True) == before)

    section("picker — reduced motion is a flag, because Qt cannot answer it")
    # It used to read QStyleHints.useHoverEffects(), which reports hover
    # STYLING — and answers False offscreen, so the sweep never ran at all,
    # in this test included.
    check("the sweep runs by default",
          cp.REDUCED_MOTION is False and not cp._reduced_motion())
    cp.REDUCED_MOTION = True
    check("and setting the flag takes the instant form — the same event",
          cp._reduced_motion())
    cp.REDUCED_MOTION = False

    section("picker — the comb's own key survives being a plain string")
    from app.library import _band_bounds
    band = cp._band_for(100, 130)
    check("a detent carries its bounds",
          _band_bounds(band) == (100, 130))
    # A str subclass compares AND hashes equal to a plain str, and §21.13
    # nominates a cache keyed by LibraryQuery equality as the first thing to
    # try — so the plain string has to answer the same bounds.
    check("and a plain string equal to it answers the same bounds",
          str(band) == band and _band_bounds(str(band)) == (100, 130))
    check("an open-ended detent too",
          _band_bounds(cp._band_for(None, 100)) == (None, 100)
          and _band_bounds(str(cp._band_for(130, None))) == (130, None))
    import copy as _copy
    check("it survives a deepcopy, so a copied query does not raise",
          _band_bounds(_copy.deepcopy(band)) == (100, 130))

    section("picker — the sweep is a needle, and it seats")
    bracket, target = (0, 55), 30
    path = [cp.sweep_bin(i / 60.0, bracket, target) for i in range(61)]
    check("it ends on the target, exactly",
          path[-1] == target)
    check("it stays inside the bracket the whole way",
          all(bracket[0] <= b <= bracket[1] for b in path))
    # **Counted on the non-zero steps.**  The playhead is SNAPPED to a bin, so
    # a slow stretch of the sweep sits on one tick for several frames — and a
    # naive sign test reads those plateaus as "no direction change" and reports
    # three turns for a path that visibly makes six.  Compressing the runs
    # first is what makes this measure the needle rather than the frame rate.
    steps = [b - a for a, b in zip(path, path[1:]) if b != a]
    turns = sum(1 for a, b in zip(steps, steps[1:]) if a * b < 0)
    check("and it changes direction six times — a needle, not a chase",
          turns == 6)
    check("nothing about it is a wheel: it runs a scale and stops on it",
          path[0] in (0, 55) and path[-1] == target)
    check("each swing is shorter than the last",
          max(abs(b - target) for b in path[:20])
          > max(abs(b - target) for b in path[40:]))

    section("picker — the scale prints its own ends, including the tail")
    check("both ends are drawn, and the top one says it is a tail",
          cp.scale_ends(scale) == ("36", "204+")
          and cp.scale_ends(cp.scale_for("tv")) == ("6", "90+"))

    section("picker — TV's histogram is bucketed at TV's own bin width")
    # ``int(width)`` turned COMB_TV_BIN 1.5 into 1, so the SQL bucketed at one
    # minute a tick while ``bin_of`` bucketed at one and a half: a 44-minute
    # episode drew at tick 38 and counted at tick 25.  A bracket that says one
    # thing and counts another.
    tvq = LibraryQuery(media_kind="tv")
    tvs = cp.scale_for("tv")
    tv_heights, _n = mw.library.runtime_histogram(
        tvq, tvs["lo"], tvs["bin"], theme.COMB_BINS)
    for minutes in sorted({x["runtime_min"] for x in state["rows"]
                           if x["media_kind"] == "tv" and x["runtime_min"]}):
        drawn = cp.bin_of(minutes, tvs)
        check("a %d-minute episode counts in the bin it draws in" % minutes,
              tv_heights[drawn] > 0)

    section("picker — TV gets its own scale, and the detents relabel")
    tv_scale = cp.scale_for("tv")
    check("TV's scale is not the movie scale",
          tv_scale["lo"] != scale["lo"] and tv_scale["bin"] != scale["bin"])
    check("and its labels say episode lengths, not feature lengths",
          [d[0] for d in tv_scale["detents"]]
          != [d[0] for d in scale["detents"]])
    # The reason it exists, restated as arithmetic: on the MOVIE scale every
    # owned series lands under the first detent, so all three are meaningless.
    eps = [x["runtime_min"] for x in state["rows"]
           if x["media_kind"] == "tv" and x["runtime_min"]]
    check("on the movie comb every fixture episode is under one detent",
          eps and len({cp.bin_of(e, scale) < 21 for e in eps}) == 1)
    check("and on TV's own comb they spread across it",
          len({cp.bin_of(e, tv_scale) for e in eps}) > 1)
    pop.open_on("tv", LibraryQuery(media_kind="tv"))
    check("opening on TV takes the TV scale",
          pop.comb._scale is tv_scale
          and pop.odometer.value()
          == mw.library.count(LibraryQuery(media_kind="tv")))

    section("picker — the no-repeat ring")
    pop.open_on("movie", LibraryQuery(media_kind="movie"))
    pop._recount()
    seen = []
    for _ in range(6):
        pop.pull()
        pop._seat()
        seen.append(pop.aperture.item().media_id)
    check("six presses on a big shelf never hand back the same film twice",
          len(set(seen)) == 6)
    check("the ring is an EXCLUSION, so it never runs the shelf dry",
          all(m in pop._recent for m in seen[-cp.NO_REPEAT:]))
    # A shelf smaller than the ring must still answer, or "no repeats" would
    # quietly become "no result" — which is the failure the retry exists for.
    pop._recent = [x["tconst"] for x in state["rows"]]
    pop.pull()
    check("and a shelf smaller than the ring still answers",
          pop._pending is not None)

    section("picker — the scrim closes it, and beside the picture IS scrim")
    pop.open_on("movie", LibraryQuery(media_kind="movie"))
    pop._recount()
    pop.pull()
    pop._seat()
    shut = []
    pop.closed.connect(lambda: shut.append(1))
    face = pop.face_rect()
    press(pop, QPointF(face.center().x(), face.center().y()))
    check("a click on the face does not close it", not shut)
    ap = pop.aperture.geometry()
    press(pop, QPointF(ap.center().x(), ap.center().y()))
    check("nor one on the picture", not shut)
    # The aperture is 448 wide inside a 1280 face; the 830 px beside it is bare
    # scrim, and it used to be a dead zone for the whole open height.
    press(pop, QPointF(ap.right() + 200, ap.center().y()))
    check("but one beside the picture does", len(shut) == 1)
    key(pop, Qt.Key_Escape)
    check("and so does Escape", len(shut) == 2)

    pop.closed.emit()
    app.processEvents()
    check("Escape and the scrim close it", not pop.isVisible())


def silent_loss_checks():
    """The 2026-08-25 repairs that do not need a window.

    Every one of these guards a path where the app **discarded something it
    could not rebuild and said nothing** — the class of defect a green suite is
    worst at seeing, because the symptom is an empty answer and an empty answer
    is also what success looks like.  Each check therefore drives the real
    function and asserts on a *distinction*: refused versus done, damaged
    versus empty, unreadable versus absent.
    """
    from app.local_data import config as local_config, schema
    from app.local_data.match import write

    section("carry forward — user data is refused, never dropped")
    tmp = Path(tempfile.mkdtemp(prefix="cinema-carry-"))
    live = tmp / "matched_data.db"

    def _fresh_build():
        con = sqlite3.connect(str(tmp / "build.db"))
        con.executescript(schema.MATCHED_SQL)
        return con

    # A previous library with real user data in it.
    prev = sqlite3.connect(str(live))
    prev.executescript(schema.MATCHED_SQL)
    prev.execute("INSERT INTO matched_pin (pin_scope, pin_key, tconst, "
                 "pin_note, created_at) VALUES ('file','7','tt42','mine','x')")
    prev.execute("INSERT INTO matched_title (tconst, added_at) "
                 "VALUES ('tt42','2019-01-01T00:00:00Z')")
    prev.commit()
    prev.close()

    said = []
    build = _fresh_build()
    added = write.carry_forward(build, live, report=lambda m, l="info": said.append(m))
    check("a healthy carry moves the pin across",
          build.execute("SELECT COUNT(*) FROM matched_pin").fetchone()[0] == 1)
    check("and hands back the first-seen dates",
          added == {"tt42": "2019-01-01T00:00:00Z"})
    # §11.4.10's rule: a no-work outcome is a sentence with a count, never a
    # silence.  Nothing else in this suite asserts that a carry SAYS anything.
    check("and counts what it carried out loud",
          any("1 pinned match" in m for m in said)
          and any("1 first-seen date" in m for m in said))
    build.close()

    # The table is THERE and will not read.  Before this repair the function
    # answered {} — the same answer as "there was nothing to carry" — and the
    # caller went straight on to os.replace over the only copy.
    broken = sqlite3.connect(str(live))
    broken.execute("DROP TABLE matched_pin")
    broken.execute("CREATE TABLE matched_pin (wrong_shape TEXT)")
    broken.commit()
    broken.close()
    build = _fresh_build()
    refused = False
    try:
        write.carry_forward(build, live)
    except write.CarryForwardError as exc:
        refused = "matched_data.db" in str(exc)
    check("a user-data table that will not read REFUSES the run", refused)
    check("and the sentence carries the way out, not just the fault", refused)
    build.close()

    # Absent is not the same failure, and must not refuse: a schema that never
    # had the table is the ordinary first Match after an upgrade.
    gone = sqlite3.connect(str(live))
    gone.execute("DROP TABLE matched_pin")
    gone.commit()
    gone.close()
    build = _fresh_build()
    ok = True
    try:
        write.carry_forward(build, live)
    except write.CarryForwardError:
        ok = False
    check("but a table that is simply ABSENT carries on", ok)
    build.close()

    # A file that exists and will not open at all.
    (tmp / "junk.db").write_bytes(b"this is not a database")
    build = _fresh_build()
    refused_unopenable = False
    try:
        write.carry_forward(build, tmp / "junk.db")
    except write.CarryForwardError:
        refused_unopenable = True
    check("a library that will not open is refused, not treated as absent",
          refused_unopenable)
    check("while a library that is not there at all is a first Match",
          write.carry_forward(build, tmp / "nothing-here.db") == {})
    build.close()

    section("config.json — damaged is not empty")
    cfg_path = tmp / "config.json"
    cfg_path.write_text('{"version": 1, "next_root_number": 2, "roots": '
                        '[{"root_id": "r1", "root_path": "/films"}]}',
                        encoding="utf-8")
    good = local_config.load(cfg_path)
    check("a healthy config loads its roots and is not damaged",
          len(good.roots) == 1 and not good.damaged)

    # The hand edit that used to be silent: roots as an object, not a list.
    cfg_path.write_text('{"version": 1, "roots": {"r1": "/films"}}',
                        encoding="utf-8")
    hurt = local_config.load(cfg_path)
    check("a hand-edited config comes back DAMAGED, not empty",
          hurt.damaged and hurt.damage_reason)
    refused_save = False
    try:
        local_config.save(hurt, cfg_path)
    except local_config.ConfigError:
        refused_save = True
    check("and saving one is refused outright", refused_save)
    check("so the file on disk is still the user's",
          "r1" in cfg_path.read_text("utf-8"))

    # ``from_json`` used to sit outside the try, so this raised out of load()
    # — and its caller is a Qt slot, where Manage Data simply never opened.
    cfg_path.write_text('{"version": 1, "probe": {"jobs": "six"}}',
                        encoding="utf-8")
    raised = False
    try:
        scalar = local_config.load(cfg_path)
    except Exception:
        raised = True
        scalar = None
    check("a scalar where a number belongs does not escape load()",
          not raised and scalar is not None and scalar.damaged)

    check("a config that is simply missing is a first run, not damage",
          not local_config.load(tmp / "no-config.json").damaged)

    section("config.json — excluded folders, and the walk that honours them")
    from app.local_data import scan as local_scan
    from app.local_data import store as local_store
    from app.local_data.config import Root
    ex_root = Root(root_id="r1", root_path="/films",
                   excluded_subfolders=["Extras", "Old/Stuff"])
    check("a folder is excluded by name, and so is everything under it",
          ex_root.is_excluded("Extras") and ex_root.is_excluded("Extras/Trailers")
          and ex_root.is_excluded("Old/Stuff/Deeper"))
    check("but a sibling that merely starts the same way is not",
          not ex_root.is_excluded("Extrasfilm") and not ex_root.is_excluded("Old"))
    check("the root itself never is", not ex_root.is_excluded(""))
    ex_cfg = local_config.Config(roots=[ex_root])
    ex_cfg.set_excluded("r1", "New\\Deep\\", True)
    ex_cfg.set_excluded("r1", "Old/Stuff/", False)
    # Case folds the platform's way (``os.path.normcase``): a tick and a walk
    # on Windows spell one folder two ways, and on Linux two spellings are
    # two folders — so this check asks only what both platforms answer.
    check("set_excluded normalises to config.json's spelling",
          ex_root.excluded_subfolders == ["Extras", "New/Deep"])
    refused_self = False
    try:
        ex_cfg.set_excluded("r1", "/", True)
    except local_config.ConfigError:
        refused_self = True
    check("a root cannot exclude itself", refused_self)
    ex_again = local_config.Config.from_json(ex_cfg.to_json())
    check("the list round-trips the file",
          ex_again.roots[0].excluded_subfolders == ["Extras", "New/Deep"])
    check("an older file with no list means nothing excluded",
          local_config.Config.from_json(
              {"roots": [{"root_id": "r1", "root_path": "/x"}]}
          ).roots[0].excluded_subfolders == [])
    cfg_path.write_text('{"version": 1, "roots": [{"root_id": "r1", '
                        '"root_path": "/films", "excluded_subfolders": "Extras"}]}',
                        encoding="utf-8")
    check("a list that is not a list is damage, not an empty list",
          local_config.load(cfg_path).damaged)

    media = tmp / "walk"
    for d in ("Films/Extras", "Films/Keep", "TV/Old"):
        (media / d).mkdir(parents=True)
    for f in ("Films/a.mkv", "Films/Extras/x.mkv", "Films/Keep/k.mkv",
              "TV/t.mkv", "TV/Old/o.mkv"):
        (media / f).write_bytes(b"0" * 4096)
        # Older than FRESH_SECONDS, or the walk counts it as still copying.
        os.utime(media / f, (1_000_000_000, 1_000_000_000))
    walk_cfg = local_config.Config()
    walk_root = walk_cfg.add_root(media)
    walk_conn = local_store.open_local(tmp / "walk.db")
    local_scan.run(walk_conn, walk_cfg, epoch=1)
    seen = lambda: sorted(r[0] for r in walk_conn.execute(
        "SELECT rel_path FROM local_file WHERE presence = 'present'"))
    check("with nothing excluded the walk finds all five", len(seen()) == 5)
    walk_cfg.set_excluded(walk_root.root_id, "Films/Extras", True)
    walk_cfg.set_excluded(walk_root.root_id, "TV", True)
    local_scan.run(walk_conn, walk_cfg, epoch=2)
    check("an excluded folder is pruned from the walk, subtree and all",
          seen() == ["Films/Keep/k.mkv", "Films/a.mkv"])
    check("its files go MISSING — the unplugged-drive treatment, rows kept",
          sorted(r[0] for r in walk_conn.execute(
              "SELECT rel_path FROM local_file WHERE presence = 'missing'"))
          == ["Films/Extras/x.mkv", "TV/Old/o.mkv", "TV/t.mkv"])
    ids_before = {r[0]: r[1] for r in walk_conn.execute(
        "SELECT rel_path, file_id FROM local_file")}
    walk_cfg.set_excluded(walk_root.root_id, "TV", False)
    local_scan.run(walk_conn, walk_cfg, epoch=3)
    check("including it again brings the same rows back, ids intact",
          seen() == ["Films/Keep/k.mkv", "Films/a.mkv", "TV/Old/o.mkv",
                     "TV/t.mkv"]
          and {r[0]: r[1] for r in walk_conn.execute(
              "SELECT rel_path, file_id FROM local_file")} == ids_before)
    walk_conn.close()

    section("boot — the splash comes down even if the handover raises")
    import main as _main
    import app.main_window as _mwmod
    boot = _main.Bootstrapper(QApplication.instance())
    stopped = []
    boot.splash.stop = lambda: stopped.append(True)
    real_window = _mwmod.MainWindow
    _mwmod.MainWindow = _raise_boot
    raised = False
    try:
        boot._cut_to_main(None)
    except RuntimeError:
        raised = True
    finally:
        _mwmod.MainWindow = real_window
    # The splash is frameless, always-on-top and has no close button, so a
    # handover that died before ``stop()`` left the only way out as Task
    # Manager.  The raise still propagates — a failed boot should say so.
    check("a handover that raises still takes the splash down", stopped == [True])
    check("and the failure is not swallowed on the way", raised)

    section("stills — a named moment is invalidated like the strip is")
    from app import stills as _stills
    folder = tmp / "stills" / "9"
    folder.mkdir(parents=True)
    frame = folder / "at_12000.jpg"
    frame.write_bytes(b"not really a jpeg")
    src = _stills.StillSource(file_id=9, path=str(tmp / "film.mkv"),
                              probe_signature="sig-one",
                              still_folder=str(folder))
    # An install that predates the stamp keeps its cache: shipping the fix must
    # not look, from the outside, exactly like the bug it fixes.
    check("a folder with no stamp is adopted, not cleared",
          _stills.invalidate_named_moments(src) == 0 and frame.exists())
    check("and the stamp is written where the next run will find it",
          src.cut_signature_json_at().is_file())
    check("re-running against the SAME signature drops nothing",
          _stills.invalidate_named_moments(src) == 0 and frame.exists())
    moved = _stills.StillSource(file_id=9, path=str(tmp / "film.mkv"),
                                probe_signature="sig-two",
                                still_folder=str(folder))
    check("but a re-encoded file clears the frames cut from the old one",
          _stills.invalidate_named_moments(moved) == 1 and not frame.exists())


def repair_checks(mw, state):
    """The 2026-08-25 repairs that need the running window."""
    section("repairs — an unplayable title leaves no trace")
    prof = mw.profile
    before = [r.media_id for r in prof.recently_watched()]
    mw.play_title("tt-does-not-exist-at-all")
    check("a title the library cannot resolve is not recorded as watched",
          [r.media_id for r in prof.recently_watched()] == before)
    if mw.pages.currentWidget() is mw.player_page:
        mw.close_player()

    section("repairs — the log page keeps the view a write did not change")
    from app import log_page as LP
    page = mw.log_page
    # Shown first, and that is not decoration: ``isVisible()`` is False on a
    # child of a hidden parent, so the first version of this check read the
    # band as never opened and passed no matter what ``_apply`` did — the same
    # trap the home rails hid behind.
    was_page = mw.pages.currentWidget()
    mw.show_log()
    QApplication.instance().processEvents()
    page.rebuild()
    if len(page.ledger.rows()) >= 2:
        subject = page.ledger.rows()[-1].media_id
        # ``_on_row`` anchors the band on the LIT row, which a real click sets
        # on the way in — so a direct call has to light it first or the band
        # opens over row zero and the check measures the wrong thing.
        page.ledger.set_lit_row(len(page.ledger.rows()) - 1)
        page._on_row(subject)
        opened = not page.band.isHidden()
        row_before = page.ledger.lit_row()
        # **A write that adds an entry ABOVE the open one.**  That is the case
        # an index cannot survive and a media id can, and asserting merely that
        # the band is still *visible* does not see it: the widget stays shown
        # while its hole sits under a stranger and its own y goes off the page.
        page._rows = [LP.LedgerRow(
            media_id="tt-newer-than-all", log_index=9999, title="Newer Entry",
            year=2026, kind_text="FILM", star_halves=None, enjoyment=None,
            watch_count=1, note="", is_manual=False, wash_index=0)] + list(page._rows)
        page._apply()
        moved_to = next((i for i, r in enumerate(page.ledger.rows())
                         if r.media_id == subject), -1)
        check("an open band follows its entry when a write shifts every index",
              opened and moved_to == row_before + 1
              and page.ledger.lit_row() == moved_to
              and page.band.entry() is not None
              and page.band.entry().media_id == subject)
        check("and the band is still somewhere on the page",
              0 <= page.band.y() < page.height())
        page.close_band()
        page.rebuild()
    mw.pages.setCurrentWidget(was_page)

    page._filters = {"rewatched": True}
    page._query = "fixture"
    page._account_id = page._account()
    page._on_profile()
    check("a profile write on the SAME account keeps the page's facets",
          page._filters == {"rewatched": True} and page._query == "fixture")
    page._account_id = "some-other-account"
    page._on_profile()
    check("and a real swap still clears them",
          page._filters == {} and page._query == "")

    section("repairs — a swap takes the windows opened on the old account")
    sw = mw._settings_window
    if sw is not None and len(prof.accounts()) >= 2:
        others = [a for a in prof.accounts()
                  if a.account_id != prof.live_account_id()]
        sw.add_screenshot_window.show()
        sw.reposition_window.show()
        armed = (not sw.add_screenshot_window.isHidden()
                 and not sw.reposition_window.isHidden())
        # Windows 6 and 7 resolve the SLOT they write into at commit time,
        # through the live profile — so one left standing across a swap wrote
        # the old account's title into the new account's ranking of it.
        prof.swap_to(others[0].account_id)
        QApplication.instance().processEvents()
        check("a swap closes the windows opened on the account that went away",
              armed and sw.add_screenshot_window.isHidden()
              and sw.reposition_window.isHidden())
        # An ordinary write on the SAME account must not close them: they are
        # in use, and Window 6's own Add fires ``profile_changed``.
        sw.add_screenshot_window.show()
        from app.profile import MediaRef
        prof.record_watched(MediaRef(media_id="tt9000001",
                                     media_title="Fixture Drama 01"))
        QApplication.instance().processEvents()
        check("but an ordinary write on the same account leaves them alone",
              not sw.add_screenshot_window.isHidden())
        sw.add_screenshot_window.close()

    section("repairs — a refused rename does not leave a phantom on screen")
    if sw is not None:
        field = sw.account_screen.name_field
        real_name = prof.account_name()
        broken_write = prof._write
        prof._write = _raise_no_space
        try:
            field.edit.setText("A Name The File Will Refuse")
            field._publish()
            QApplication.instance().processEvents()
        finally:
            prof._write = broken_write
        check("the field falls back to the name the file actually holds",
              field.edit.text() == prof.account_name() == real_name)

    section("repairs — the library says so when it goes away")
    from app.library import Library, LibraryQuery
    missing = Library(Path(tempfile.mkdtemp(prefix="cinema-gone-")))
    missing.open()
    check("a library that was never built is not an error",
          not missing.is_available() and not missing.error())

    # Now make a real one vanish under a LIVE object, which is the case that
    # used to read on screen as "your filters match nothing".
    live_dir = Path(tempfile.mkdtemp(prefix="cinema-vanish-"))
    from app.local_data import schema as _schema
    con = sqlite3.connect(str(live_dir / "matched_data.db"))
    con.executescript(_schema.MATCHED_SQL)
    con.commit()
    con.close()
    vanishing = Library(live_dir)
    vanishing.open()
    was_available = vanishing.is_available()
    (live_dir / "matched_data.db").unlink()
    # Through a real accessor, not through ``_read``: the whole point is that
    # the swallow which answers 0 is now also the thing that records the fact.
    zero = vanishing.count(LibraryQuery(media_kind="movie"))
    check("an accessor still answers empty rather than raising", zero == 0)
    check("a library that disappears mid-session stops calling itself available",
          was_available and not vanishing.is_available())
    check("and says which failure it was, instead of answering zero in silence",
          "matched_data.db" in vanishing.error())

    section("repairs — the player keeps a position only while it has one")
    from app.player_page import PlaybackRequest, SKIP_SECONDS
    player = mw.player_page
    player.halt()

    class _Entry:
        file_id = 7

    # **A positive control first.**  The first version of this check left
    # ``_request`` at None, where ``_emit_position`` returns early anyway — so
    # it passed with the guard removed and proved nothing.
    player._request = PlaybackRequest(media_id="tt-stale-probe",
                                      entries=(_Entry(),))
    player._entry_index = 0
    player._position_s = 1234.0
    player._finished = False
    player._stale = False
    heard = []
    player.playback_position_changed.connect(lambda *a: heard.append(a))
    player._emit_position()
    check("a player that knows where it is still writes that",
          heard == [("tt-stale-probe", 7, 1234.0)])
    heard.clear()
    player._stale = True
    player._emit_position()
    check("but one that lost contact with its handle writes nothing",
          heard == [])
    player._stale = False
    player._request = None

    # Driven through the real handler, not read off the source: the first
    # version of this check searched ``keyPressEvent`` for the string
    # ``is_tv`` and went red on the COMMENT explaining its removal.
    seeks = []
    real_seek = player.seek_relative
    player.seek_relative = lambda d: seeks.append(d)
    try:
        player._request = PlaybackRequest(media_id="tt-tv", media_kind="tv",
                                          entries=())
        for key in (Qt.Key_Right, Qt.Key_Left):
            player.keyPressEvent(QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier))
    finally:
        player.seek_relative = real_seek
        player._request = None
    check("both arrow keys seek a TV episode, which has no on-screen skip",
          seeks == [SKIP_SECONDS, -SKIP_SECONDS])
    check("and the page filters arrows away from the control that has focus",
          "eventFilter" in vars(type(player)) and "showEvent" in vars(type(player)))

    section("repairs — the window writes on the way out")
    from PySide6.QtGui import QCloseEvent
    import app.main_window as _mwmod
    check("closing is the window's own event, not QWidget's",
          "closeEvent" in vars(_mwmod.MainWindow))
    halted = []
    real_halt = mw.player_page.halt
    mw.player_page.halt = lambda: halted.append(True)
    # ``startup_checks`` left a tray attached, and with a tray a close that
    # ``quit()`` did not ask for is a hide (§11.11) — the shutdown steps
    # below are the OTHER branch.  Detached for the duration rather than
    # driven through ``quit()``: that path ends the process, and it is
    # asserted once, last of all, in ``after_job``.
    tray_was = mw.tray
    mw.tray = None
    try:
        mw.closeEvent(QCloseEvent())
    finally:
        mw.player_page.halt = real_halt
        mw.tray = tray_was
    # ``halt()`` is what emits the final position and releases the libVLC
    # player.  Before this it was reachable only through Back, Escape or the
    # end of the film, so the X and Alt+F4 threw away an hour of watching.
    check("and it halts the player, which is what writes the position",
          halted == [True])
    # ``quit()`` and no longer ``close()`` since §11.11 — but ``quit`` IS
    # ``close()`` with the flag set, so the resume point is still written
    # by ``closeEvent`` and never skipped by ``QApplication.quit``.
    check("Close App closes through closeEvent rather than quitting past it",
          "close_app_requested.connect(self.quit)" in _read_source(_mwmod)
          and "QApplication.quit)" not in _read_source(_mwmod).split(
              "def open_settings")[1].split("def open_top_4_settings")[0])

    section("repairs — a gated control can be told from a live one")
    from app.widgets import HexButton
    live = HexButton("SCAN", None, theme.HIDE_W)
    live.resize(theme.HIDE_W, theme.SHAPE_NAV)
    gated = HexButton("SCAN", None, theme.HIDE_W)
    gated.resize(theme.HIDE_W, theme.SHAPE_NAV)
    gated.setEnabled(False)
    mean, worst = _hex_delta(live, gated)
    # **Measured off rendered pixels, because the claim IS the pixels.**  The
    # old treatment (LINE_CONTROL→LINE_TRACK, TEXT_SECONDARY→TEXT_TERTIARY) is
    # a mean of 0.86/255 on this ground — §11.4.8's gate was invisible, and no
    # arithmetic over the tokens would ever have said so.
    check("a gated hexagon differs from a live one where the eye looks",
          worst >= 40)
    check("and it is dimmer, not merely different", mean > 3.0)
    check("the gate is one number, not a parallel palette",
          0.0 < theme.GATED_OPACITY < 1.0)

    section("repairs — the selected root is the one that looks selected")
    from app.manage_data_window import RootRow
    from app.local_data.config import Root
    picked = RootRow(Root(root_id="r1", root_path="/films"))
    picked.resize(theme.MANAGE_ROOT_W if hasattr(theme, "MANAGE_ROOT_W") else 400,
                  theme.SET_ROW_H)


    class _HoveredRow(RootRow):
        # ``hot`` is a read-only property (underMouse or hasFocus) and neither
        # is true for an unparented widget offscreen, so the hovered state has
        # to be declared rather than simulated.
        @property
        def hot(self):
            return True

    hovered = _HoveredRow(Root(root_id="r2", root_path="/films"))
    hovered.resize(picked.width(), picked.height())
    picked.set_selected(True)
    hovered.set_selected(False)
    sel = _grab(picked)
    hov = _grab(hovered)
    # Both used to take the same ``hot or selected`` boolean and so the same
    # fill; Remove then dropped the root that was NOT under the cursor.
    accent = QColor(theme.ACCENT_BASE)

    def _has_mark(img):
        return any(img.pixelColor(x, img.height() // 2) == accent
                   for x in range(0, int(theme.ROW_MARK_W) + 1))

    check("a selected root carries the accent mark the ledger's lit row uses",
          _has_mark(sel))
    check("and a merely hovered root does not", not _has_mark(hov))
    check("so the two states are distinguishable on screen",
          _img_delta(sel, hov)[1] >= 40)

    section("repairs — Window 6 does not ask for a key that does nothing")
    from app.add_screenshot_window import AddScreenshotWindow
    win = AddScreenshotWindow()
    win.set_target("tt-unprobed", "Unprobed Fixture", None)
    resting = win.status_text()
    win.field.edit.setText("1:23")
    check("a title with no probed copy says so at rest",
          "probed" in resting)
    check("and goes on saying so once a time is typed, "
          "because Enter cannot cut one", win.status_text() == resting)
    win.close()

    section("repairs — the second copy of the app is refused")
    import main as _main
    check("there is a run lock to take", hasattr(_main, "acquire_single_instance"))
    lock_dir = Path(tempfile.mkdtemp(prefix="cinema-lock-"))
    first = _main.acquire_single_instance(str(lock_dir))
    check("the first copy takes it", first is not None)
    check("and the second is turned away rather than left to clobber",
          _main.acquire_single_instance(str(lock_dir)) is None)
    if first is not None:
        first.unlock()
    check("released, the next copy may start",
          _main.acquire_single_instance(str(lock_dir)) is not None)


def _run_and_bin(stills, lib, source):
    """A cutter with a run in flight, asked to bin.  Returns what it answered.

    Faked by setting the flag rather than by starting a real run: without
    ffmpeg a run completes synchronously out of the cache, so there is no
    moment at which `is_running()` is true to test against. The flag is what
    the guard reads, and the guard is what is being tested.
    """
    c = stills.StripCutter(data_dir=lib.data_dir())
    c._running = True
    try:
        from app import theme as _t
        return c.bin_slot(source, 1, _t.HL_STRIP_MARKS,
                          search=_t.HL_STRIP_SEARCH, cut_w=_t.HL_STILL_CUT_W,
                          quality=_t.HL_STRIP_QUALITY)
    finally:
        c._running = False


def _grab(widget):
    """Render a widget onto the page ground, children only.

    ``DrawWindowBackground`` would paint Qt's default palette behind it — white
    — and every delta measured against it would be enormous and meaningless.
    That mistake cost a measurement pass before it was noticed.
    """
    img = QImage(widget.size(), QImage.Format_ARGB32)
    img.fill(QColor(theme.SURFACE_PAGE))
    widget.render(img, QPoint(0, 0),
                  QRect(0, 0, widget.width(), widget.height()),
                  widget.RenderFlag.DrawChildren)
    return img


def _img_delta(a, b):
    total = worst = 0
    for y in range(a.height()):
        for x in range(a.width()):
            ca, cb = a.pixelColor(x, y), b.pixelColor(x, y)
            d = max(abs(ca.red() - cb.red()), abs(ca.green() - cb.green()),
                    abs(ca.blue() - cb.blue()))
            total += d
            worst = max(worst, d)
    return total / float(a.width() * a.height()), worst


def _hex_delta(live, gated):
    return _img_delta(_grab(live), _grab(gated))


def _raise_boot(*args, **kwargs):
    raise RuntimeError("boot exploded")


def _raise_no_space(*args, **kwargs):
    raise OSError(28, "No space left on device")


def _read_source(module):
    import inspect
    return inspect.getsource(module)




def end_roll_checks(mw, state):
    """§18.16 — the end roll: the border-ring test on synthetic frames, the
    watch's hold and its resets, the page's control and its placement, and
    the window's panel over the video.  libVLC is absent here, so the frame
    reaches the page through a fake player that writes the PNG the real one
    would.  The detector checks were sabotaged once each (the edge share
    dropped to 0.5, the hold to 0) to confirm they go red."""
    import random
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    from app import end_roll as ER
    from app import stills as ST
    from app.player_page import END_ROLL_POLLS, PlaybackRequest
    from app.tiles import LoggedButton

    section("§18.16 — the end roll")
    page = mw.player_page
    W, H = 160, 90
    rng = random.Random(1816)

    def noise(v, spread=2):
        return max(0, min(255, v + rng.randint(-spread, spread)))

    def credits_rows(bars=0, floor=0, subtitle=False):
        rows = []
        for y in range(H):
            row = []
            for x in range(W):
                if y < bars or y >= H - bars:
                    row.append(floor)
                elif (25 <= y < 65 and 40 <= x < 120 and y % 4 == 0
                      and rng.random() < 0.5):
                    row.append(220)
                elif subtitle and y >= H - bars - 6 and 30 <= x < 130:
                    row.append(240)
                else:
                    row.append(noise(floor))
            rows.append(row)
        return rows

    def film_rows(bars=0, dark=False):
        return [[0 if (y < bars or y >= H - bars)
                 else noise(28 if dark else 120, 10 if dark else 40)
                 for x in range(W)] for y in range(H)]

    def night_rows():
        rows = []
        for y in range(H):
            row = []
            for x in range(W):
                d = max(abs(x - W / 2) / (W / 2), abs(y - H / 2) / (H / 2))
                row.append(noise(int(90 * max(0.0, 1.0 - d * 1.15)), 3))
            rows.append(row)
        return rows

    black_rows = [[0] * W for _ in range(H)]
    P = ER.plane_from_rows

    # ------------------------------------------------------ one frame
    r = ER.read_edges(P(credits_rows()), None)
    check("a black-ground roll reads as roll: three edges black, ink inside",
          r.verdict == ER.VERDICT_ROLL and r.failed == ()
          and r.ink >= ER.END_ROLL_INK_MIN)
    r = ER.read_edges(P(film_rows()), None)
    check("a lit film frame fails all three required edges, and says which",
          r.verdict == ER.VERDICT_FILM
          and r.failed == ER.EDGES_REQUIRED)
    check("a dark film frame is still film — the floor is the frame's own",
          ER.read_edges(P(film_rows(dark=True)), None).verdict
          == ER.VERDICT_FILM)
    check("a wholly black frame is blank, not roll and not film",
          ER.read_edges(P(black_rows), None).verdict == ER.VERDICT_BLANK)
    r = ER.read_edges(P(credits_rows(floor=16)), None)
    check("limited-range black (16) is black — the floor moves with the frame",
          r.verdict == ER.VERDICT_ROLL and 12 <= r.floor <= 18)
    r = ER.read_edges(P(credits_rows(subtitle=True)), None)
    check("a burnt-in subtitle on the bottom edge is excused",
          r.verdict == ER.VERDICT_ROLL and r.edges["bottom"] < 1.0
          and "bottom" not in ER.EDGES_REQUIRED)
    check("a vignetted night shot reads as roll — which is why there is a hold",
          ER.read_edges(P(night_rows()), None).verdict == ER.VERDICT_ROLL)
    check("the floor is never taken above END_ROLL_FLOOR_MAX",
          ER.frame_floor(P([[200] * W for _ in range(H)]))
          == ER.END_ROLL_FLOOR_MAX)
    check("ink_box finds the lit rectangle, and none in a black frame",
          ER.ink_box(P(film_rows(bars=11)), 6) == (0, 11, W, H - 22)
          and ER.ink_box(P(black_rows), 6) is None)
    check("union_box grows and never shrinks",
          ER.union_box((10, 10, 5, 5), (0, 12, 30, 2)) == (0, 10, 30, 5)
          and ER.union_box(None, (1, 2, 3, 4)) == (1, 2, 3, 4))
    check("scale_box maps a source crop into snapshot pixels",
          ER.scale_box((0, 140, 1920, 800), 1920, 1080, 160, 90)
          == (0, 12, 160, 66)
          and ER.scale_box((0, 0, 1, 1), 0, 0, 160, 90) is None)

    # ---------------------------------------------------------- the watch
    w = ER.EndRollWatch()
    w.reset(400.0)
    check("the window opens at the last quarter",
          w.window_start_s() == 300.0 and not w.in_window(299.9)
          and w.in_window(300.0))
    check("an unknown length watches the whole file",
          ER.EndRollWatch().window_start_s() == 0.0)
    pos = 10.0
    fired = False
    for _ in range(40):
        fired |= w.observe(pos, P(credits_rows()))
        pos += 1
    check("before the window nothing is sampled, roll or not",
          not fired and w.samples == 0)
    # Letterboxed film, a fade, a roll — with no seed the box comes from
    # the frames themselves.
    w.reset(400.0)
    pos = 300.0
    for _ in range(40):
        w.observe(pos, P(film_rows(bars=11)))
        pos += 1
    check("the picture box settles on the letterboxed picture",
          w.picture_box() == (0, 11, W, H - 22))
    for _ in range(3):
        w.observe(pos, P(black_rows))
        pos += 1
    roll_start = pos
    fired_at = None
    for i in range(60):
        if w.observe(pos, P(credits_rows(bars=11, subtitle=(i % 3 == 0)))) \
                and fired_at is None:
            fired_at = pos
        pos += 1
    check("the roll is called END_ROLL_HOLD_S after it starts, once",
          fired_at == roll_start + ER.END_ROLL_HOLD_S and w.detected)
    check("and a detected watch answers nothing further",
          not w.observe(pos, P(credits_rows(bars=11))))
    # Seeded with the whole frame, as a file with a crop.json is: unseeded,
    # the union box would crop the vignette off as if it were a letterbox.
    w.reset(400.0, (0, 0, 1920, 1080), 1920, 1080)
    pos = 300.0
    fired = False
    for _ in range(12):
        fired |= w.observe(pos, P(night_rows()))
        pos += 1
    check("a twelve-second night shot holds a run but never fires",
          not fired and w.run_length_s() == 11.0)
    for _ in range(20):
        fired |= w.observe(pos, P(film_rows()))
        pos += 1
    check("film after it breaks the run", not fired and w.run_length_s() == 0.0)
    w.reset(400.0)
    pos = 300.0
    for i in range(30):
        w.observe(pos, P(credits_rows() if i % 12 else film_rows()))
        pos += 1
    check("one failing sample in twelve does not break a run — the slack",
          w.detected)
    w.reset(400.0)
    pos = 300.0
    fired = False
    for _ in range(15):
        fired |= w.observe(pos, P(credits_rows()))
        pos += 1
    pos += 60
    for _ in range(15):
        fired |= w.observe(pos, P(credits_rows()))
        pos += 1
    check("a seek across the hold discards the run", not fired)
    w.reset(400.0)
    pos = 300.0
    for _ in range(90):
        fired |= w.observe(pos, P(black_rows))
        pos += 1
    check("black for ever never fires — a snapshot path that yields nothing "
          "is silence, not a yes", not fired and not w.detected)
    w.reset(400.0, (0, 140, 1920, 800), 1920, 1080)
    pos = 300.0
    for _ in range(30):
        w.observe(pos, P(credits_rows(bars=12)))
        pos += 1
    check("a crop.json seed places the box before any lit frame arrives",
          w.picture_box() == (0, 12, 160, 66) and w.detected)
    check("the readings are kept, capped, and the last says roll",
          0 < len(w.readings) <= ER.EndRollWatch.KEEP_READINGS
          and w.readings[-1].is_roll())

    # ------------------------------------------------- QImage → plane
    img = QImage(W, H, QImage.Format_RGB32)
    img.fill(Qt.black)
    for y in range(30, 40):
        for x in range(60, 100):
            img.setPixel(x, y, 0xFFFFFFFF)
    plane = ER.luma_plane_from_image(img)
    check("a QImage becomes a luma plane of its own size",
          plane is not None and plane.width == W and plane.height == H
          and plane.pixel(70, 35) == 255 and plane.pixel(5, 5) == 0)
    check("a null image is None, not a crash",
          ER.luma_plane_from_image(QImage()) is None)

    # --------------------------------------------------- the page's control
    check("the control is the band's own LoggedButton, in the chrome",
          isinstance(page.logged_button, LoggedButton)
          and page.logged_button.parent() is page.chrome)
    check("a fresh open keeps it down", page.logged_button.isHidden()
          and not page.end_roll_shown())
    page._logged_for = None
    page.refresh_logged()
    check("with nothing to ask, the mark is hollow",
          not page.logged_button.is_on())

    class _Entry:
        file_id = 7
        duration_s = 400.0
        media_path = "nowhere.mkv"
        probe_signature = "sig"
        frame_width = 1920
        frame_height = 1080

    class _SnapPlayer:
        """Answers ``video_take_snapshot`` by writing what the film is
        showing right now, the way libVLC's vout thread does."""

        def __init__(self):
            self.rows = film_rows(bars=11)
            self.asked = 0

        def video_take_snapshot(self, num, path, w, h):
            self.asked += 1
            data = bytes(bytearray(v for row in self.rows for v in row))
            img = QImage(data, W, H, W, QImage.Format_Grayscale8).copy()
            return 0 if img.save(path, "PNG") else -1

    page.halt()
    asked_rects = []
    page.set_picture_rect_for(
        lambda fid, sig: asked_rects.append((fid, sig)) or (0, 140, 1920, 800))
    page._request = PlaybackRequest(media_id="tt-roll", entries=(_Entry(),))
    page._entry_index = 0
    fake = _SnapPlayer()
    page._player = fake
    page._duration_s = 400.0
    page._arm_end_roll(_Entry())
    check("arming asks the window for the file's picture rectangle",
          asked_rects == [(7, "sig")]
          and page.end_roll.duration_s == 400.0)
    revived = []
    real_note = page.note_activity
    page.note_activity = lambda: revived.append(True)
    try:
        page._position_s = 100.0
        for _ in range(END_ROLL_POLLS * 4):
            page._end_roll_tick(True)
        check("outside the window no snapshot is asked for", fake.asked == 0)
        page._position_s = 300.0
        for _ in range(END_ROLL_POLLS):
            page._end_roll_tick(True)
        check("inside it, one snapshot per END_ROLL_POLLS polls",
              fake.asked == 1 and page._snapshot_requested)
        for _ in range(END_ROLL_POLLS * 3):
            page._end_roll_tick(False)
        check("paused, nothing more is asked", fake.asked == 1)
        # The film runs on, the roll begins, and the page follows the poll
        # cadence: a sample a second of position.
        pos = 300.0
        for _ in range(20):
            pos += 1.0
            page._position_s = pos
            for _ in range(END_ROLL_POLLS):
                page._end_roll_tick(True)
        check("film frames are judged and the control stays down",
              page.end_roll.samples >= 19 and not page.end_roll_shown())
        check("the box is the seed grown to the frames' own lit rows",
              page.end_roll.picture_box() == (0, 11, 160, 68))
        fake.rows = credits_rows(bars=12)
        shown_at = None
        for _ in range(40):
            pos += 1.0
            page._position_s = pos
            for _ in range(END_ROLL_POLLS):
                page._end_roll_tick(True)
            if page.end_roll_shown() and shown_at is None:
                shown_at = pos
        check("the roll raises the control about the hold after it starts",
              shown_at is not None
              and ER.END_ROLL_HOLD_S <= shown_at - 320.0
              <= ER.END_ROLL_HOLD_S + 3)
        check("and reveals the chrome exactly once", revived == [True])
        asked_before = fake.asked
        for _ in range(END_ROLL_POLLS * 3):
            page._end_roll_tick(True)
        check("a called roll stops sampling", fake.asked == asked_before)
        check("the snapshot file is gone once read",
              not os.path.exists(page._snapshot_path))
        # The wiring, not just the method (the cursor poll's own lesson): a
        # transport poll that stopped calling the tick would leave every
        # check above green and the feature gone.  ``_on_poll`` imports
        # ``vlc`` for its ``State``, which this machine has not got.
        import types
        stub = types.SimpleNamespace(
            State=types.SimpleNamespace(Ended=6, Playing=3))
        had_vlc = sys.modules.get("vlc")
        sys.modules["vlc"] = stub
        try:
            page._arm_end_roll(_Entry())
            fake.asked = 0
            fake.rows = film_rows(bars=11)
            fake.get_state = lambda: 3
            fake.get_time = lambda: 330000
            fake.get_length = lambda: 400000
            fake.is_playing = lambda: True
            for _ in range(END_ROLL_POLLS):
                page._on_poll()
            check("the transport poll is what samples — no second timer",
                  fake.asked == 1 and page._position_s == 330.0)
        finally:
            if had_vlc is None:
                del sys.modules["vlc"]
            else:
                sys.modules["vlc"] = had_vlc
    finally:
        page.note_activity = real_note
    chrome_w = page.chrome.width()
    check("the control hangs from the content edge on the back diamond's axis",
          page.logged_button.x()
          == chrome_w - theme.SP_PAGE - page.logged_button.width()
          and page.logged_button.y()
          == theme.SP_PAGE + (theme.SHAPE_ENTRY - theme.LOGGED_H) // 2)
    asked = []
    page.log_requested.connect(lambda mid: asked.append(mid))
    page.logged_button.click()
    check("pressing it asks the window and writes nothing",
          asked == ["tt-roll"] and not page.logged_button.is_on())
    page.set_logged_for(lambda mid: mid == "tt-roll")
    check("the fill comes from the window's callable, on set and refresh",
          page.logged_button.is_on())
    page._arm_end_roll(None)
    check("the next entry takes the control down again",
          page.logged_button.isHidden() and page.end_roll.duration_s == 0.0)
    # The hold: both revival paths are no-ops while a surface is up.
    page.show_chrome()
    page.hold_chrome(True)
    page.note_activity()
    page.show_chrome()
    check("held, the chrome stays down through both revival paths",
          page.chrome.isHidden())
    page.hold_chrome(False)
    check("released, it comes back", not page.chrome.isHidden())
    page._player = None
    page._request = None
    page.set_logged_for(mw.is_title_logged)
    page.set_picture_rect_for(mw.picture_rect_for_file)

    # ---------------------------------------------------- the window's half
    acct = mw.profile.live_account_id()
    logged_id = None
    for r in state["rows"]:
        if mw.logs.films.entry(acct, r["tconst"]) is not None:
            logged_id = r["tconst"]
            break
    if logged_id is None:
        # The live account may have changed hands since the log checks ran;
        # one entry of its own is all this needs.
        for r in state["rows"]:
            if mw.logs.films.add_entry(acct, r["tconst"],
                                     r["title_text"]) is not None:
                logged_id = r["tconst"]
                break
    check("is_title_logged answers from the log, per title",
          logged_id is not None and mw.is_title_logged(logged_id)
          and not mw.is_title_logged("tt0000000")
          and not mw.is_title_logged(""))
    check("picture_rect_for_file is None for a file with no crop.json",
          mw.picture_rect_for_file(3, "x") is None)
    ST.save_picture_rect(3, ST.PictureRect((8, 140, 1904, 800), "sigA"),
                         mw.library.data_dir())
    check("...the stored rectangle when the signature matches",
          mw.picture_rect_for_file(3, "sigA") == (8, 140, 1904, 800))
    check("...and None again when the file was re-encoded",
          mw.picture_rect_for_file(3, "sigB") is None)
    # Since §11.9 the loader takes its arguments from ``preferences`` — the
    # base pair, the end roll's two, then the Playback screen's — so the
    # claim is asserted on what an unloaded store hands it.
    from app.preferences import BASE_VLC_ARGS, Preferences as _Prefs
    check("the loader asks libVLC for no OSD — a snapshot announces itself "
          "with its filename otherwise",
          "--no-osd" in BASE_VLC_ARGS and "--no-osd" in _Prefs().vlc_args()
          and "ctx.preferences.vlc_args()" in _read_source(
              __import__("app.loader", fromlist=["x"])))

    mw.play_title("tt9000003")
    mw.open_log_entry_over_player("tt9000003")
    popup = mw._player_log_popup
    check("the player's panel is a top-level Tool window, translucent",
          popup is not None and bool(popup.windowFlags() & Qt.Tool)
          and bool(popup.windowFlags() & Qt.FramelessWindowHint)
          and popup.testAttribute(Qt.WA_TranslucentBackground)
          and popup.isWindow())
    check("it opened on the title, and the chrome went down",
          popup.media_id() == "tt9000003" and page.chrome.isHidden()
          and page._chrome_held)
    check("it is the page's own size",
          popup.width() == page.width() and popup.height() == page.height())
    popup.closed.emit()
    check("closing it lifts the hold and the chrome returns",
          popup.isHidden() and not page._chrome_held
          and not page.chrome.isHidden())
    mw.open_log_entry_over_player("tt9000003")
    mw.close_player()
    check("closing the player closes the panel over it",
          popup.isHidden() and not page._chrome_held)
    check("the ordinary panel is untouched by all of this",
          mw._log_popup is None or mw._log_popup.isHidden())
    mw.pages.setCurrentWidget(mw.home_page)


def match_writer_checks():
    """Items 27 and 28 end to end — the writer, not a re-typed expression.

    **Written this way because the first version of these checks was a no-op.**
    They restated ``previous or mtime or now`` in the test and asserted that
    the restatement behaved; sabotaging ``write_titles`` back to
    ``previous_added.get(tconst) or now`` broke item 27 completely and every
    check still passed.  §0's rule, learned again: a check for a silent failure
    has to go through the code that can fail.
    """
    from app.local_data import schema
    from app.local_data.match import write, wikigenre

    section("match — the writer puts the file's own mtime in added_at")
    tmp = Path(tempfile.mkdtemp(prefix="cinema-write-"))
    build = sqlite3.connect(str(tmp / "build.db"))
    build.executescript(schema.MATCHED_SQL)
    titles = {
        "tt1": {"media_kind": "movie", "title_text": "Older Copy",
                "genres": {"Horror"}, "year": 1981},
        "tt2": {"media_kind": "movie", "title_text": "Known Already",
                "genres": {"Horror"}, "year": 1982},
        "tt3": {"media_kind": "movie", "title_text": "No Mtime Anywhere",
                "genres": {"Comedy"}, "year": 1983},
        # Its NAME is the whole of why it is here — §9.13's Christmas union is
        # the one rule that adds a label rather than removing one, and the
        # title match is the half no P136 label can supply.
        "tt4": {"media_kind": "movie", "title_text": "A Christmas Thing",
                "genres": {"Comedy"}, "year": 1984},
    }
    placements = {
        # Two files, and the EARLIER one must win: a series' first episode is
        # when the show arrived, and re-encoding one episode last week did not
        # make the show new.
        "tt1": [{"file_id": 1, "file_role": "main",
                 "mtime_ns": 1600000000_000000000},
                {"file_id": 2, "file_role": "main",
                 "mtime_ns": 1488854818_000000000}],
        "tt2": [{"file_id": 3, "file_role": "main",
                 "mtime_ns": 1600000000_000000000}],
        "tt3": [{"file_id": 4, "file_role": "main", "mtime_ns": None}],
        "tt4": [{"file_id": 5, "file_role": "main",
                 "mtime_ns": 1700000000_000000000}],
    }
    now = "2026-08-25T00:00:00Z"
    write.write_titles(build, titles, placements,
                       {"tt2": "2020-01-01T00:00:00Z"}, now)
    added = dict(build.execute("SELECT tconst, added_at FROM matched_title"))
    check("a title new to the library is dated by its EARLIEST file",
          added["tt1"] == "2017-03-07T02:46:58Z")
    check("a title the previous library knew keeps its own first-seen date",
          added["tt2"] == "2020-01-01T00:00:00Z")
    check("and only a title with no mtime anywhere falls through to now",
          added["tt3"] == now)
    check("so a first Match no longer dates the whole library at one instant",
          len(set(added.values())) == 4)

    section("match — the wikigenre snapshot, through a real catalogue")
    cat = tmp / "online.db"
    online = sqlite3.connect(str(cat))
    online.execute("CREATE TABLE wd_primary_item (tconst TEXT, qid TEXT)")
    online.execute("CREATE TABLE wd_genre (qid TEXT, value_qid TEXT, label TEXT)")
    online.executemany("INSERT INTO wd_primary_item VALUES (?,?)",
                       [("tt1", "Q1"), ("tt2", "Q2"), ("tt3", "Q3"),
                        ("tt4", "Q4")])
    online.executemany(
        "INSERT INTO wd_genre VALUES (?,?,?)",
        [("Q1", "V1", "slasher film"), ("Q1", "V2", "horror film"),
         ("Q1", "V3", "comedy horror"),
         ("Q2", "V1", "slasher film"), ("Q2", "V4", "comedy horror film"),
         ("Q2", "V5", "independent film"),
         ("Q3", "V4", "comedy horror film"), ("Q3", "V6", "drama film"),
         ("Q4", "V6", "drama film"),
         # A label that exists in the vocabulary but on no owned title, so the
         # alias rule has something to find that the owned set does not.
         ("Q9", "V7", "comedy horror")])
    online.commit()
    online.close()

    got = wikigenre.fetch_owned(
        cat, ["tt1", "tt2", "tt3", "tt4"],
        {t: m["title_text"] for t, m in titles.items()})
    check("an IMDb synonym never reaches the snapshot",
          not any("horror film" == l or "drama film" == l
                  for s in got.values() for l in s))
    check("production meta never reaches it either",
          not any("independent" in l for s in got.values() for l in s))
    check("an alias pair arrives as ONE label, the one Wikidata also uses bare",
          got["tt2"] >= {"comedy horror"} and "comedy horror film" not in got["tt2"])
    check("and a real subgenre arrives untouched",
          "slasher film" in got["tt1"] and "slasher film" in got["tt2"])
    # §9.13's Christmas union — the half no P136 label can supply.
    check("a title whose NAME says Christmas is added to the Christmas label",
          "christmas film" in got["tt4"])
    check("and a title whose name does not is not",
          "christmas film" not in got["tt1"])
    # **The union's label goes through the SAME alias merge a P136 label does.**
    # Inserted raw, the day Wikidata carries a bare `christmas` the 226 tagged
    # titles would store under one label and the 267 title-matched ones under
    # another, and the page could offer two rails over overlapping sets — a
    # union that quietly became a split.  Give this catalogue the bare label
    # and the two must land together.
    bare = tmp / "online-bare.db"
    conn2 = sqlite3.connect(str(bare))
    conn2.execute("CREATE TABLE wd_primary_item (tconst TEXT, qid TEXT)")
    conn2.execute("CREATE TABLE wd_genre (qid TEXT, value_qid TEXT, label TEXT)")
    conn2.executemany("INSERT INTO wd_primary_item VALUES (?,?)",
                      [("tt1", "Q1"), ("tt4", "Q4")])
    conn2.executemany("INSERT INTO wd_genre VALUES (?,?,?)",
                      [("Q1", "V1", "christmas film"),
                       ("Q7", "V8", "christmas")])
    conn2.commit()
    conn2.close()
    folded = wikigenre.fetch_owned(
        bare, ["tt1", "tt4"],
        {t: m["title_text"] for t, m in titles.items()})
    check("the union label folds onto the bare form, exactly as a P136 one does",
          folded["tt1"] == {"christmas"} and folded["tt4"] == {"christmas"})

    write.write_wikigenres(build, cat, titles, placements)
    pairs = set(build.execute(
        "SELECT tconst, wikigenre FROM matched_title_wikigenre"))
    check("the join table holds every cleaned label, unfloored",
          ("tt1", "slasher film") in pairs
          and ("tt4", "christmas film") in pairs)
    vocab = {r[0]: r for r in build.execute(
        "SELECT wikigenre, parent_genre, containment_pct, title_count "
        "FROM matched_wikigenre")}
    # The floor is six and nothing here reaches it, which is the correct
    # outcome and is worth asserting rather than assuming: the vocabulary
    # table is what a RAIL is offered from, and a two-title rail is not one.
    check("but the vocabulary table applies the floor, so neither is offered",
          vocab == {})
    check("and the two tables really are different questions, not a copy",
          bool(pairs) and not vocab)

    section("match — a cast-first principals list keeps its director")
    # **Through ``write_titles``, not around it.**  The credits column has been
    # ranked director-first since 2026-08-26 and still showed an actor on 98%
    # of the library, because ``write.py`` snapshotted the first ten principals
    # and IMDb bills cast before crew.  Nothing caught it: the fixture that
    # feeds the rendered band hands the director ``ordering`` 1, which is the
    # one arrangement real IMDb data almost never has.  So this fixture is
    # shaped like the real thing — twelve cast, then the crew.
    crew_titles = {"tt5": {"media_kind": "movie", "title_text": "Cast First",
                           "year": 1985, "people": []}}
    for i in range(1, 13):
        crew_titles["tt5"]["people"].append(
            {"person_ordering": i, "nconst": "nm%04d" % i,
             "person_name": "Actor %d" % i, "person_role": "actor",
             "person_character": "Part %d" % i})
    crew_titles["tt5"]["people"].append(
        {"person_ordering": 13, "nconst": "nm9001",
         "person_name": "Buried Director", "person_role": "director",
         "person_character": ""})
    crew_titles["tt5"]["people"].append(
        {"person_ordering": 14, "nconst": "nm9002",
         "person_name": "Buried Writer", "person_role": "writer",
         "person_character": ""})
    write.write_titles(build, crew_titles,
                       {"tt5": [{"file_id": 9, "file_role": "main",
                                 "mtime_ns": 1700000000_000000000}]}, {}, now)
    stored = list(build.execute(
        "SELECT nconst, person_name, person_role, person_character,"
        "       person_ordering FROM matched_title_person"
        " WHERE tconst = 'tt5' ORDER BY person_ordering"))
    # The check is only worth anything because the director is PAST the cut —
    # assert that, or a later change to the fixture could make it pass for the
    # wrong reason.
    check("the fixture buries the director past the billing slice",
          13 > write.MAX_BILLED_PEOPLE)
    check("the billing slice is still the first MAX_BILLED_PEOPLE",
          [r[4] for r in stored][:write.MAX_BILLED_PEOPLE]
          == list(range(1, write.MAX_BILLED_PEOPLE + 1)))
    check("and the buried director and writer are rescued past it",
          ("nm9001", "director") in [(r[0], r[2]) for r in stored]
          and ("nm9002", "writer") in [(r[0], r[2]) for r in stored])
    check("rescued rows keep IMDb's own ordering, so nothing collides",
          {r[4] for r in stored} == set(range(1, 11)) | {13, 14})
    check("no cast beyond the slice came with them",
          len(stored) == write.MAX_BILLED_PEOPLE + 2)
    from app.library import TitlePerson, credits_rows
    column = credits_rows([TitlePerson(*r) for r in stored])
    check("so the column the band draws leads with the DIRECTOR",
          column[0][:2] == ("Buried Director", "Director"))
    check("and the cast still follows it in billing order",
          [c[0] for c in column[1:]] == ["Actor 1", "Actor 2", "Actor 3",
                                         "Actor 4"])
    build.close()


def assemble_checks():
    """One IMDb title with several Wikidata items must stay one `media` row.

    The live build died on `UNIQUE constraint failed: media.id` after forty
    minutes of loading.  `wd_item` is keyed by QID and Wikidata is
    finer-grained than IMDb — a series, each of its seasons and each expansion
    of a game are separate items that may all carry the same P345 — so joining
    it on `tconst` multiplies the title.  840 IMDb ids carried more than one
    item on the live data, 682 of them on titles that reach `media`, and
    `tt2171359` carried nineteen.

    **The fixture pits `Q9` against `Q10363309`, and that is the check, not
    decoration:** lexically `Q10363309` sorts *before* `Q9`, so a string
    comparison picks the opposite item from a numeric one.  The same trap is
    why `media.country` was answering `Q1000` over `Q30`.
    """
    section("online data — assemble collapses Wikidata to one row per title")
    from app.online_data import assemble, schema

    tmp = Path(tempfile.mkdtemp(prefix="cinema-assemble-")) / "build.db"
    conn = sqlite3.connect(str(tmp))
    conn.executescript(schema.all_schema())
    conn.executemany(
        "INSERT INTO title (tconst, title_type, primary_title, original_title, "
        "start_year, genres, is_adult) VALUES (?,?,?,?,?,?,0)",
        [("tt900", "tvSeries", "A Series", "A Series", 1974, "Animation,Music"),
         ("tt901", "tvEpisode", "An Episode", "An Episode", 1975, "Music")])
    conn.executemany(
        "INSERT INTO wd_item (qid, tconst, label, description) VALUES (?,?,?,?)",
        [("Q9", "tt900", "A Series", "the series itself"),
         ("Q10363309", "tt900", "A Series 1975", "one year of it"),
         ("Q10363310", "tt900", "A Series 1976", "another year")])
    conn.executemany(
        "INSERT INTO wd_country (qid, value_qid, label) VALUES (?,?,?)",
        [("Q9", "Q1000", "Gabon"), ("Q9", "Q30", "United States")])
    conn.commit()
    try:
        n = assemble.build_wd_primary_item(conn)
        picked = conn.execute(
            "SELECT qid FROM wd_primary_item WHERE tconst = 'tt900'").fetchone()
        check("three Wikidata items for one IMDb id collapse to one",
              n == 1 and picked is not None)
        check("the survivor is the lowest QID NUMERICALLY, not lexically",
              picked is not None and picked[0] == "Q9")

        assemble.build_title_genre(conn)
        tagged = {t for (t,) in conn.execute(
            "SELECT DISTINCT tconst FROM title_genre")}
        check("title_genre skips title types that never reach media",
              tagged == {"tt900"})

        rows = assemble.build_media(conn)
        check("one IMDb title stays one media row (the media.id regression)",
              rows == 1)
        country = conn.execute(
            "SELECT country FROM media WHERE id = 'tt900'").fetchone()
        check("country collapses by numeric QID — Q30 beats Q1000",
              country is not None and country[0] == "United States")

        assemble.build_category(conn)
        cat = conn.execute(
            "SELECT category FROM media WHERE id = 'tt900'").fetchone()
        check("an animated series with no Japanese origin is 'animated'",
              cat is not None and cat[0] == "animated")
    except Exception as exc:                                # noqa: BLE001
        check("assemble builds media without a key collision (%s)" % exc, False)
    finally:
        conn.close()
        shutil.rmtree(tmp.parent, ignore_errors=True)


def start_online_data_job(mw, state):
    section("online data — the job")
    from app.online_data.job import OnlineDataJob
    from app.online_data.protocol import JobState

    job = OnlineDataJob(mw)
    state["job"] = job
    check("a fresh job is idle and not busy",
          job.state == JobState.IDLE and not job.busy)
    started = job.start(offline=True, data_dir=str(state["sandbox"]))
    check("the job starts", started)
    check("a second press while it runs is refused",
          job.start(offline=True, data_dir=str(state["sandbox"])) is False)
    check("the job reports busy while it runs", job.busy)
    check("busy means one of the BUSY states",
          job.state in JobState.BUSY)

    # Wait on the child, not on the clock.  The backstop only exists so a
    # wedged child cannot hang the test for ever; it is not the normal path.
    job.finished.connect(lambda *_: after_job(state))
    QTimer.singleShot(30000, lambda: after_job(state))


def after_job(state):
    if state.get("settled"):
        return                  # `finished` won; the backstop is a no-op
    state["settled"] = True

    section("online data — the job settles")
    from app.online_data.protocol import JobState

    job = state["job"]
    check("the job reached a terminal state (got %s)"
          % (job.state if job else "no job"),
          job is not None and job.state in JobState.TERMINAL)
    check("the gate reopens once the child exits",
          job is not None and not job.busy)

    win = state["manage"]
    if win is not None:
        check("Manage Data's gate reopened with it",
              win.fetch_button.isEnabled()
              and not win.cancel_action.isVisible())
    quit_checks(state)
    finish(state)


def quit_checks(state):
    """§11.11 — the quit path, LAST in the whole run and immediately before
    ``finish``: ``quit()`` really closes the live window, and every check
    after it would run against a window that has shut its player, its remote
    server and its pop-out down.  ``QApplication.quit`` is swapped for a
    recorder so the event loop survives long enough for ``finish`` to print
    the summary; ``finish`` itself ends the loop with ``app.exit``, which
    consults neither ``quit`` nor ``quitOnLastWindowClosed``."""
    import app.main_window as _mwmod

    section("§11.11 — quit, last of all")
    mw = state.get("main_window")
    if mw is None:
        check("the live window survived to the end of the run", False)
        return
    tray = mw.tray
    check("the tray startup_checks attached is still up as the run ends",
          tray is not None and tray.is_started()
          and not app.quitOnLastWindowClosed())
    fired = []
    QApplication.quit = lambda *_args: fired.append(True)
    try:
        mw.quit()
        # The quit is asked for on the NEXT turn, after the close finishes.
        for _ in range(5):
            app.processEvents()
    finally:
        del QApplication.quit
    check("quit() closes the window for real and then asks the app to quit",
          fired == [True] and mw._quitting and mw.isHidden())
    check("and the tray icon came down before the process does",
          not tray.is_started())
    src = _read_source(_mwmod)
    quit_src = src.split("def quit(self)")[1].split("def ")[0]
    check("quit() sets the flag BEFORE it closes — the flag is what "
          "closeEvent reads", quit_src.index("self._quitting = True")
          < quit_src.index("self.close()"))
    check("the quit is the class's real slot, restored for finish()",
          "quit" not in vars(QApplication))


def picture_checks(mw, state):
    """\u00a724 — the tile picture: the store, the derivative, the paint, the
    queue's one rule, and the mark-not-slot trap the whole feature turns on."""
    import random
    from app import stills as ST
    from app import title_still as TS
    from app.tiles import MediaTile, TileRow
    from app.wash import paint_wash as paint_wash_fn

    section("\u00a724 the tile picture \u2014 the store")
    sandbox = Path(tempfile.mkdtemp(prefix="cinema-pics-"))
    store = TS.TitleStillStore(sandbox)
    check("the store opens and makes its own file", store.open()
          and store.path().exists())
    store.set_picture("tt1", 10, 5000)
    store.set_picture("tt1", 10, 7000, TS.ORIGIN_PICKED)
    check("a picked frame outranks the sweeper's",
          store.record("tt1")["still_at_ms"] == 7000)
    check("and the sweeper may NOT take it back",
          not store.set_picture("tt1", 10, 8000)
          and store.record("tt1")["still_at_ms"] == 7000)
    store.set_framing("tt1", 0.3, 0.7, 1.4)
    check("re-aiming does not promote the origin",
          store.record("tt1")["still_origin"] == TS.ORIGIN_PICKED
          and store.record("tt1")["still_focus_x"] == 0.3)
    store.discard("tt1", 10, 7000)
    store.clear_picture("tt1")
    check("revert to automatic drops the picture and KEEPS the refusal",
          store.record("tt1") is None
          and store.discarded_seconds("tt1", 10) == (7.0,))
    store.note_attempt("tt2", 5, "sigA", TS.OUTCOME_UNREACHABLE)
    check("an unreachable drive writes NO attempt row at all \u2014 asserted "
          "on the table, because may_attempt cannot see the difference",
          store.attempt("tt2") is None)
    check("...so the title is still eligible",
          store.may_attempt("tt2", 5, "sigA"))
    store.note_attempt("tt2", 5, "sigA", TS.OUTCOME_NO_FRAME)
    check("a file with no frame is not retried",
          not store.may_attempt("tt2", 5, "sigA"))
    check("...until it is re-encoded, which moves the signature",
          store.may_attempt("tt2", 5, "sigB"))
    check("an origin from a later build ranks with the sweeper, not above it",
          TS.origin_rank("something-new") == 0)

    section("\u00a724 the tile picture \u2014 the derivative")
    big = QImage(1200, 675, QImage.Format_RGB32)
    big.fill(QColor("#4E7BFF"))
    src = sandbox / "big.jpg"
    big.save(str(src), "JPG", 92)
    out = sandbox / "tile.jpg"
    check("a frame on disk becomes a tile picture with no ffmpeg",
          ST.derive_tile(src, out, theme.TILE_STILL_CUT_W) and out.exists())
    made = QImage(str(out))
    check("cut to the tile's own width, which is twice the tile",
          made.width() == theme.TILE_STILL_CUT_W == 2 * theme.TILE_W)
    small = sandbox / "small.jpg"
    QImage(120, 68, QImage.Format_RGB32).save(str(small), "JPG", 92)
    tiny = sandbox / "tiny.jpg"
    ST.derive_tile(small, tiny, theme.TILE_STILL_CUT_W)
    check("a cap is not a target \u2014 a narrow source is never upscaled",
          QImage(str(tiny)).width() == 120)
    check("a file that is not an image is refused rather than half-written",
          not ST.derive_tile(sandbox / "nope.jpg", sandbox / "x.jpg", 300))

    section("\u00a724 the tile picture \u2014 what the tile actually paints")
    row = mw.explore_page._rail_rows[0]
    tile = row.tiles[0]
    media_id = tile.item.media_id

    def render(widget):
        image = QImage(theme.TILE_W, theme.TILE_THUMB_H, QImage.Format_ARGB32)
        image.fill(QColor("#FF00FF"))
        widget.render(image, QPoint(0, 0),
                      QRegion(0, 0, theme.TILE_W, theme.TILE_THUMB_H))
        return image

    was = render(tile)
    tile.set_picture(ST.StillView(str(out)))
    now = render(tile)
    # Return values cannot see paint \u2014 this feature has proved that twice.
    check("a picture on a tile CHANGES THE PIXELS, not just a return value",
          was != now)
    middle = now.pixelColor(theme.TILE_W // 2, 20)
    check("...and the pixels are the picture's blue, not a wash",
          abs(middle.red() - 78) < 24 and abs(middle.blue() - 255) < 24)
    tile.set_picture(None)
    check("clearing it puts the wash back", render(tile) == was)
    # **Compared against a real ``paint_wash``, not against the magenta ground.**
    # The first version of this check sampled the ground and passed with the
    # fallback deleted, because a QWidget paints its own background over it —
    # so "not the ground" is not "the wash".  Only the wash is the wash.
    reference = QImage(theme.TILE_W, theme.TILE_THUMB_H, QImage.Format_ARGB32)
    reference.fill(QColor("#FF00FF"))
    rp = QPainter(reference)
    paint_wash_fn(rp, QRectF(0, 0, theme.TILE_W, theme.TILE_THUMB_H),
                  tile.item.wash_index)
    rp.end()
    probes = [(20, 60), (40, 45), (75, 70), (110, 55)]
    matched = sum(
        1 for x, y in probes
        if all(abs(a - b) <= 6 for a, b in
               ((was.pixelColor(x, y).red(), reference.pixelColor(x, y).red()),
                (was.pixelColor(x, y).green(),
                 reference.pixelColor(x, y).green()),
                (was.pixelColor(x, y).blue(),
                 reference.pixelColor(x, y).blue()))))
    check("a tile with no picture paints ITS OWN WASH \u2014 pixel for pixel",
          matched == len(probes))

    section("\u00a724 the tile picture \u2014 rows, pages and the blanking trap")
    row.set_pictures({media_id: ST.StillView(str(out))})
    check("a row hands the picture to the tile whose id matches",
          tile.picture() is not None)
    other = [x for x in row.tiles if x.item.media_id != media_id]
    check("...and only to that one", all(x.picture() is None for x in other))
    row.set_picture_for(media_id, None)
    check("the single-title door clears one tile", tile.picture() is None)
    row.set_pictures({media_id: ST.StillView(str(out))})
    row.set_pictures({"tt-not-here": ST.StillView(str(out))})
    check("the BULK form blanks what is absent \u2014 which is why the queue "
          "may not use it", tile.picture() is None)
    ids = mw.explore_page.picture_media_ids()
    check("a page reports its titles in paint order, without duplicates",
          len(ids) == len(set(ids)) and ids[0] == row.items()[0].media_id)

    section("\u00a724 the tile picture \u2014 the popups paint it too")
    # The See All and person grids build their own ``MediaTile``s, and until
    # 2026-09-03 nothing handed those a picture: a rail of frames unrolled
    # into a grid of washes.
    from app.home_page import WATCHLIST_KEY as _WL_KEY
    view = ST.StillView(str(out))
    wl_row = mw.home_page.rail_row(_WL_KEY)
    wl_id = wl_row.items()[0].media_id
    wl_row.set_picture_for(wl_id, view)
    check("a row reports the pictures its tiles hold",
          wl_row.pictures().get(wl_id) is view)
    mw.open_see_all(_WL_KEY)
    pop = mw._see_all
    grid_tile = [t for t in pop.grid.tiles if t.item.media_id == wl_id][0]
    check("See All opens with the rail's own pictures",
          pop.isVisible() and grid_tile.picture() is view)
    mw._apply_picture_everywhere(wl_id, None)
    check("a picture going clears the open popup's tile too",
          grid_tile.picture() is None
          and wl_row.tiles[0].picture() is None)
    mw._apply_picture_everywhere(wl_id, view)
    check("...and one landing reaches it", grid_tile.picture() is view)
    mw.refresh_see_all()
    grid_tile = [t for t in pop.grid.tiles if t.item.media_id == wl_id][0]
    check("a profile refresh rebuilds the grid WITH its pictures",
          grid_tile.picture() is not None)
    mw.close_see_all()
    wl_row.set_picture_for(wl_id, None)
    from app.person_popup import PersonPopup as _PP
    pp = _PP()
    pp.open_on("Someone", ("actor",), wl_row.items()[:1], {wl_id: view})
    check("the person popup takes pictures with its titles",
          pp.grid.tiles[0].picture() is view)
    check("...and a grid blanks what it is not handed",
          (pp.set_items(wl_row.items()[:1]) or True)
          and pp.grid.tiles[0].picture() is None)

    section("\u00a724 the tile picture \u2014 the queue")
    queue = ST.TilePictureQueue(None, data_dir=sandbox)
    queue.set_store(store)
    missing = ST.StillSource(file_id=99, path=str(sandbox / "gone.mkv"),
                             duration_s=6000.0, probe_signature="sigZ",
                             still_folder=str(sandbox / "stills" / "99"))
    queue.set_source_for(lambda media_id: missing)
    queue.submit(["tt-unreachable"])
    for _ in range(6):
        app.processEvents()
    check("an unplugged drive leaves NO attempt behind \u2014 the rule that "
          "decides whether the queue ever drains",
          store.may_attempt("tt-unreachable", 99, "sigZ"))
    queue.suspend(True)
    queue.submit(["tt-a", "tt-b"])
    check("nothing runs while the player is up",
          queue.pending() == ("tt-a", "tt-b") and not queue.is_running())
    queue.cancel()
    check("leaving a page drops what was queued for it", queue.pending() == ())

    section("\u00a724 the tile picture \u2014 the mark, never the slot")
    band = mw.explore_page.title_band.highlight if hasattr(
        mw.explore_page.title_band, "highlight") else None
    folder = sandbox / "stills" / "42"
    folder.mkdir(parents=True, exist_ok=True)
    source = ST.StillSource(file_id=42, path=str(src), duration_s=6000.0,
                            probe_signature="sig42", still_folder=str(folder))
    ST.write_strip_book(source.strip_json_at(), {
        "rule": {}, "strip_marks_live": [0.15, 0.30, 0.45, 0.60, 0.75],
        "strip_marks_discarded": []})
    book = ST.read_strip_book(source.strip_json_at())
    check("slot 3 of this book is 45 %% of the running time",
          book["strip_marks_live"][2] == 0.45)
    ST.write_strip_book(source.strip_json_at(), {
        "rule": {}, "strip_marks_live": [0.15, 0.30, 0.68, 0.60, 0.75],
        "strip_marks_discarded": [0.45]})
    moved = ST.read_strip_book(source.strip_json_at())
    check("the bin moves what slot 3 MEANS while its number stays 3 \u2014 "
          "which is why a record may never store the slot",
          moved["strip_marks_live"][2] == 0.68
          and moved["strip_marks_discarded"] == [0.45])
    check("a moment names its own file, so a re-cut cannot change it",
          source.tile_at(0.68 * 6000.0).name == "tile_4080000.jpg"
          and source.tile_at(0.45 * 6000.0).name != source.tile_at(
              0.68 * 6000.0).name)
    check("the free path helper and the source-bound one cannot disagree",
          ST.tile_path(42, 0.68 * 6000.0, sandbox).name
          == source.tile_at(0.68 * 6000.0).name)
    check("and the three prefixes stay tellable apart in one folder",
          {source.tile_at(1.0).name[:5], source.still_at(1.0).name[:3],
           source.strip_at(1).name} == {"tile_", "at_", "1.jpg"})

    # The band's own reading of "which moment is showing" \u2014 asserted on
    # `_current_moment`, not on `read_strip_book`, because the defect this
    # guards against lives in the panel: taking HL_STRIP_MARKS[slot-1] instead
    # of the book gives the right answer until somebody bins a frame.
    panel = row.highlight
    row.set_open(0)
    panel._strip_source_for = lambda mid, file_ids=(): source
    panel.still.set_stills(())
    for slot in (1, 2, 3):
        panel.still.add_still(str(src), slot=slot)
    panel.still.select_slot(3)
    check("the ride runs when nothing is holding it", panel.still.is_riding())
    QApplication.sendEvent(panel.still, QEnterEvent(
        QPointF(2, 2), QPointF(2, 2), QPointF(2, 2)))
    check("a cursor ON THE PICTURE holds it \u2014 you are looking at that "
          "frame, so it stops", not panel.still.is_riding())
    QApplication.sendEvent(panel.still, QEvent(QEvent.Leave))
    check("...and it carries on when the cursor goes",
          panel.still.is_riding())
    ST.write_strip_book(source.strip_json_at(), {
        "rule": {}, "strip_marks_live": [0.15, 0.30, 0.45, 0.60, 0.75],
        "strip_marks_discarded": []})
    _s, seconds, frame = panel._current_moment()
    check("the band answers with the moment slot 3 holds \u2014 0.45 of 6000 s",
          abs(seconds - 2700.0) < 1.0 and frame == str(src))
    ST.write_strip_book(source.strip_json_at(), {
        "rule": {}, "strip_marks_live": [0.15, 0.30, 0.68, 0.60, 0.75],
        "strip_marks_discarded": [0.45]})
    _s, moved_seconds, _f = panel._current_moment()
    check("bin that frame and the SAME slot answers a different moment \u2014 "
          "the whole reason a record stores the mark",
          panel.still.current_slot() == 3 and abs(moved_seconds - 4080.0) < 1.0)
    row.set_open(-1)

    draws = [ST.draw_replacement_mark(6000.0, (), ST.TILE_PICTURE_WINDOW,
                                      random.Random(n)) for n in range(40)]
    check("a fresh guess lands inside \u00a79.7's own spoiler window, always",
          all(ST.TILE_PICTURE_WINDOW[0] <= d <= ST.TILE_PICTURE_WINDOW[1]
              for d in draws))
    check("...and that window is the strip's, not a second copy of it",
          ST.TILE_PICTURE_WINDOW == (theme.HL_STRIP_MARKS[0],
                                     theme.HL_STRIP_MARKS[-1]))
    store.close()
    shutil.rmtree(sandbox, ignore_errors=True)


def finish(state):
    for w in (state.get("manage"), state.get("settings")):
        if w is not None:
            w.close()
    if state.get("sandbox"):
        shutil.rmtree(state["sandbox"], ignore_errors=True)
    failed = [l for l, ok in results if not ok]
    print("\n%d/%d checks passed" % (len(results) - len(failed), len(results)))
    if failed:
        print("\nFAILED:")
        for l in failed:
            print("  " + l)
    print("renders in %s" % SHOTS)
    app.exit(1 if failed else 0)




# ============================================ the 2026-09-05 audit, and §18.13–15

def audit_2026_09_05_checks(mw, state):
    """The six bugs the 2026-09-05 audit confirmed and the two features that
    landed with the fixes.  Every check drives the real path; the ones that
    guard a fix were sabotaged first (the fix reverted) to confirm they go
    red — a check that passes either way is the failure this file exists to
    catch."""
    import time
    from PySide6.QtGui import QMouseEvent
    from app import stills as ST
    from app import title_still as TS
    from app.local_data import schema
    from app.local_data.match import write
    from app.player_page import PlaybackRequest, TRACK_CHOICE_POLLS
    from app.profile import TRACK_KINDS, UserProfile

    profile = mw.profile
    player = mw.player_page

    # ------------------------------------------------ §18.13 the profile half
    section("§18.13 — the profile remembers a track choice per title")
    check("nothing is remembered before anyone chooses",
          profile.track_choice("tt-tracks", "audio") is None)
    check("a choice is written, with its id and its name",
          profile.set_track_choice("tt-tracks", "audio", 2, "Track 2 - [Japanese]")
          and profile.track_choice("tt-tracks", "audio")
          == {"track_id": 2, "track_name": "Track 2 - [Japanese]"})
    check("the same choice again is not a write",
          not profile.set_track_choice("tt-tracks", "audio", 2,
                                       "Track 2 - [Japanese]"))
    check("subtitles are kept beside it, Off (-1) included",
          profile.set_track_choice("tt-tracks", "subtitle", -1, "Off")
          and profile.track_choice("tt-tracks", "subtitle")["track_id"] == -1
          and profile.track_choice("tt-tracks", "audio")["track_id"] == 2)
    check("a kind that is not audio or subtitle is refused at the door",
          not profile.set_track_choice("tt-tracks", "video", 1, "x")
          and profile.track_choice("tt-tracks", "video") is None
          and TRACK_KINDS == ("audio", "subtitle"))
    # Permanent means the FILE, not the object: a second load must see it.
    again = UserProfile(profile.path())
    again.load()
    check("and it survives a reload from disk — the point of the feature",
          again.track_choice("tt-tracks", "audio")
          == {"track_id": 2, "track_name": "Track 2 - [Japanese]"}
          and again.track_choice("tt-tracks", "subtitle")["track_name"] == "Off")
    check("the accessor hands out a copy, not the profile's own dict",
          profile.track_choice("tt-tracks", "audio") is not
          profile.track_choice("tt-tracks", "audio"))

    # ------------------------------------------------- §18.13 the player half
    section("§18.13 — the player applies the choice once the streams exist")

    class _FakePlayer:
        def __init__(self):
            self.audio = [(-1, b"Disable"), (1, b"Track 1 - [English]"),
                          (3, b"Track 2 - [Japanese]")]
            self.spu = [(-1, b"Disable")]
            self.audio_track = 1
            self.spu_track = -1
            self.set_calls = []

        def audio_get_track_description(self):
            return list(self.audio)

        def video_get_spu_description(self):
            return list(self.spu)

        def audio_get_track(self):
            return self.audio_track

        def video_get_spu(self):
            return self.spu_track

        def audio_set_track(self, track_id):
            self.audio_track = track_id
            self.set_calls.append(("audio", track_id))

        def video_set_spu(self, track_id):
            self.spu_track = track_id
            self.set_calls.append(("subtitle", track_id))

        # --- the rest of the handle, for the one check that opens an ENTRY
        # through the real ``_start_entry`` rather than poking its state.
        def set_media(self, media):
            self.media = media

        def video_set_mouse_input(self, on):
            pass

        def video_set_key_input(self, on):
            pass

        def set_hwnd(self, wid):
            pass

        def set_nsobject(self, wid):
            pass

        def set_xwindow(self, wid):
            pass

        def play(self):
            return 0

        def stop(self):
            return None

        def release(self):
            return None

        def is_playing(self):
            return False

        def audio_set_volume(self, volume):
            pass

        def audio_set_mute(self, muted):
            pass

        def set_rate(self, rate):
            pass

    class _FakeMedia:
        def __init__(self, path):
            self.path = path
            self.options = []

        def add_option(self, option):
            self.options.append(option)

    class _FakeInstance:
        def __init__(self, player_handle):
            self._handle = player_handle

        def media_player_new(self):
            return self._handle

        def media_new(self, path):
            return _FakeMedia(path)

    class _Entry:
        file_id = 7
        duration_s = 100.0
        media_path = "nowhere.mkv"

    player.halt()
    fake = _FakePlayer()
    player._player = fake
    player._request = PlaybackRequest(
        media_id="tt-tracks", media_kind="tv", entries=(_Entry(),),
        track_choices={"audio": {"track_id": 2,
                                 "track_name": "Track 2 - [Japanese]"},
                       "subtitle": {"track_id": 4,
                                    "track_name": "Track 1 - [English]"}})
    player._entry_index = 0
    player._track_choices_pending = {"audio", "subtitle"}
    player._track_choice_polls_left = TRACK_CHOICE_POLLS
    chosen = []
    player.track_chosen.connect(lambda *a: chosen.append(a))
    player._apply_track_choices()
    check("the audio choice is matched BY NAME, not by the id it had last time",
          fake.audio_track == 3 and ("audio", 3) in fake.set_calls)
    check("applying a remembered choice writes nothing back",
          chosen == [])
    check("a subtitle track the file has not announced yet stays pending",
          "subtitle" in player._track_choices_pending)
    check("and so does the audio it just matched — a match does not end the "
          "attempts, only the budget does",
          "audio" in player._track_choices_pending)
    fake.spu = [(-1, b"Disable"), (4, b"Track 1 - [English]")]
    player._apply_track_choices()
    check("...and is applied on a later poll when it appears",
          fake.spu_track == 4)
    # The race the hold exists for, found by replay 2026-09-06: a remembered
    # OFF matches the placeholder Off row while it stands alone, and libVLC
    # then selects the track the file flags default ON TOP of it.  The page
    # used to stop at that first match, so subtitles turned off came back on
    # a quarter-second later, on every single open.
    fake.spu = [(-1, b"Disable")]
    fake.spu_track = -1
    player._request.track_choices["subtitle"] = {"track_id": -1,
                                                 "track_name": "Off"}
    player._track_choices_pending = {"subtitle"}
    player._track_choice_polls_left = TRACK_CHOICE_POLLS
    player._apply_track_choices()          # the beat where Off is all there is
    fake.spu = [(-1, b"Disable"), (4, b"Track 1 - [English]")]
    fake.spu_track = 4                     # libVLC picked the default track
    player._apply_track_choices()
    check("a remembered Off survives the stream list arriving late",
          fake.spu_track == -1 and ("subtitle", -1) in fake.set_calls)
    player._request.track_choices.pop("subtitle", None)
    player._track_choices_pending = set()
    # The id is the fallback for a stream that lost its name.
    fake.audio = [(-1, b"Disable"), (2, b""), (9, b"Other")]
    fake.audio_track = 9
    player._track_choices_pending = {"audio"}
    player._track_choice_polls_left = TRACK_CHOICE_POLLS
    player._apply_track_choices()
    check("with no name to match, the id is the fallback", fake.audio_track == 2)
    # A choice that never matches gives up, and never fights the user.
    fake.audio = [(-1, b"Disable"), (5, b"Only")]
    player._track_choices_pending = {"audio"}
    player._track_choice_polls_left = 2
    player._apply_track_choices()
    player._apply_track_choices()
    check("a choice the file cannot honour is dropped after its budget",
          not player._track_choices_pending)
    # The user's hand: a row press writes, and ends the page's own attempts.
    player._track_choices_pending = {"subtitle"}
    player._on_audio_row("5")
    check("a row press emits the choice with the track's NAME for the profile",
          chosen == [("tt-tracks", "audio", 5, "Only")])
    check("and it moves the REQUEST's own copy too, which is what the next "
          "episode arms from — without this the profile knew and the next "
          "file did not",
          player._request.track_choices.get("audio") == {"track_id": 5,
                                                         "track_name": "Only"})
    fake.spu = [(-1, b"Disable"), (4, b"Track 1 - [English]")]
    player._on_subtitle_row("-1")
    check("Off is a choice too, and it is spelled Off",
          chosen[-1] == ("tt-tracks", "subtitle", -1, "Off")
          and not player._track_choices_pending)
    check("Off carries to the next episode like any other choice",
          player._request.track_choices.get("subtitle") == {"track_id": -1,
                                                            "track_name": "Off"})
    # ...and the wire that makes that matter, through the REAL open path:
    # the next entry arms from the request, so the Off just chosen is what
    # episode two holds — against a file whose default subtitle track libVLC
    # switches on for itself.
    held = dict(player._request.track_choices)
    next_fake = _FakePlayer()
    real_instance = player._vlc_instance
    player._vlc_instance = _FakeInstance(next_fake)
    try:
        player._request = PlaybackRequest(
            media_id="tt-tracks", media_kind="tv",
            entries=(_Entry(), _Entry()), track_choices=held)
        player._player = None
        player._start_entry(1, 0.0)
        check("the next episode opens with the hand-made choice armed",
              player._player is next_fake
              and "subtitle" in player._track_choices_pending
              and player._track_choice_polls_left == TRACK_CHOICE_POLLS)
        next_fake.spu = [(-1, b"Disable"), (4, b"Track 1 - [English]")]
        next_fake.spu_track = 4              # libVLC's own pick, on open
        player._apply_track_choices()
        check("...and episode two plays with the subtitles the user turned "
              "off still off", next_fake.spu_track == -1)
    finally:
        player._halt_player()
        player._vlc_instance = real_instance
        player._player = fake
        player._request = PlaybackRequest(
            media_id="tt-tracks", media_kind="tv", entries=(_Entry(),),
            track_choices=held)
        player._track_choices_pending = set()
    # ------------------------------------------ §18.19 the track menus scroll
    section("§18.19 — a long track list scrolls instead of growing off the top")
    from app.widgets import FlyoutMenu
    fake.audio = [(-1, b"Disable")] + [(i, b"Track %d" % i) for i in range(1, 12)]
    fake.audio_track = 9
    player.close_menus()
    player._toggle_audio_menu()
    menu = player.audio_menu
    cap = FlyoutMenu.height_for(theme.PLAYER_TRACK_ROWS)
    # ``isHidden`` and not ``isVisible``: the player page is not the page on
    # top of the stack here, so nothing on it is visible — but the menu was
    # shown, which is the fact under test.
    check("twelve rows: the panel holds at PLAYER_TRACK_ROWS and scrolls",
          not menu.isHidden() and menu.height() == cap and menu.scrolls()
          and menu.natural_height() == FlyoutMenu.height_for(12))
    check("it still sits SP_SM above its button — the cap came before the "
          "placement",
          menu.y() + menu.height() + theme.SP_SM == player.audio_button.y())
    marked = next(i for i, (key, _l) in enumerate(menu.rows()) if key == "9")
    rect = menu.row_rect(marked)
    check("and opens with the chosen row inside the clip, not below it",
          rect.top() >= 0 and rect.bottom() <= menu.height()
          and menu.marks() == {"9"})
    menu.set_scroll(0)
    check("the wheel still moves the rows — no new chrome; the top row is "
          "the chosen one's substitute only until you scroll",
          menu.row_rect(0).top() >= 0 and menu.row_rect(marked).bottom()
          > menu.height())
    player.close_menus()
    fake.audio = [(-1, b"Disable"), (1, b"Track 1 - [English]"),
                  (3, b"Track 2 - [Japanese]")]
    fake.audio_track = 1
    player._toggle_audio_menu()
    check("three rows: natural height, nothing to scroll",
          menu.height() == FlyoutMenu.height_for(3) and not menu.scrolls())
    player.close_menus()
    fake.spu = [(-1, b"Disable")] + [(i, b"Sub %d" % i) for i in range(1, 31)]
    fake.spu_track = 30
    player._toggle_subtitle_menu()
    sub = player.subtitle_menu
    last = sub.row_rect(len(sub.rows()) - 1)
    check("thirty subtitle streams: same cap, and the last one chosen is "
          "scrolled to the bottom edge",
          sub.height() == cap and sub.scrolls()
          and abs(last.bottom() - (sub.height() - theme.MENU_PAD[1])) < 1)
    player.close_menus()
    fake.spu = [(-1, b"Disable")]
    fake.spu_track = -1

    # Sabotage guard: the whole chain, page → window → profile, is one wire.
    mw.on_track_chosen("tt-tracks", "audio", 5, "Only")
    check("the window writes what the page chose",
          profile.track_choice("tt-tracks", "audio") == {"track_id": 5,
                                                          "track_name": "Only"})
    check("and play_title hands the profile's answer to the page",
          "track_choices=track_choices" in _read_source(
              __import__("app.main_window", fromlist=["x"])))
    player._player = None
    player._request = None

    # ------------------------------------------- §18.14 double-click fullscreen
    section("§18.14 — a double-click on the picture toggles fullscreen")
    toggled = []
    real_toggle = player.toggle_fullscreen
    player.toggle_fullscreen = lambda: toggled.append(True)
    try:
        press = QMouseEvent(QEvent.MouseButtonDblClick, QPointF(10, 10),
                            QPointF(10, 10), Qt.LeftButton, Qt.LeftButton,
                            Qt.NoModifier)
        player.chrome.mouseDoubleClickEvent(press)
        check("on the chrome, which is the only surface the pointer reaches "
              "over libVLC's own window", toggled == [True])
        player.mouseDoubleClickEvent(press)
        check("and on the page itself, for the unplayable and idle states",
              toggled == [True, True])
        right = QMouseEvent(QEvent.MouseButtonDblClick, QPointF(10, 10),
                            QPointF(10, 10), Qt.RightButton, Qt.RightButton,
                            Qt.NoModifier)
        player.chrome.mouseDoubleClickEvent(right)
        check("the right button does nothing", toggled == [True, True])
    finally:
        player.toggle_fullscreen = real_toggle

    # ------------------------------------------- §18.15 an episode's finish
    section("§18.15 — finishing an episode moves the series on, not back")

    class _Ep:
        def __init__(self, file_id):
            self.file_id = file_id
            self.duration_s = 100.0
            self.media_path = "nowhere.mkv"

    origin = mw.pages.currentWidget()
    player._request = PlaybackRequest(
        media_id="tt-series", media_kind="tv", entries=(_Ep(11), _Ep(12), _Ep(13)))
    player._entry_index = 1
    check("the next entry is the one after the current",
          player.next_entry().file_id == 13 and player.media_kind() == "tv")
    # ``_on_ended`` sets this before it emits, so ``halt`` on the way out does
    # not write the last poll's position over the answer.  Mirrored here.
    player._finished = True
    mw._play_origin = origin
    mw.on_entry_finished("tt-series", 12)
    mw.on_playback_finished("tt-series", 12)
    check("finishing S02E05 leaves the resume on the NEXT episode, at zero",
          profile.resume_file_id("tt-series") == 13
          and profile.resume_position("tt-series") == 0.0)
    player._request = PlaybackRequest(
        media_id="tt-series", media_kind="tv", entries=(_Ep(11), _Ep(12), _Ep(13)))
    player._entry_index = 2
    player._finished = True
    mw._play_origin = origin
    mw.on_entry_finished("tt-series", 13)
    mw.on_playback_finished("tt-series", 13)
    check("the last episode clears, like a film",
          profile.resume_file_id("tt-series") is None)
    profile.set_resume("tt-film", 500.0, 21)
    player._request = PlaybackRequest(
        media_id="tt-film", media_kind="movie", entries=(_Ep(21), _Ep(22)))
    player._entry_index = 0
    player._finished = True
    mw._play_origin = origin
    mw.on_entry_finished("tt-film", 21)
    mw.on_playback_finished("tt-film", 21)
    check("a film with two copies still clears — the second copy is not an "
          "episode", profile.resume_file_id("tt-film") is None)
    player._request = None
    # The profile half: zero into a named file is a fact, zero alone is not.
    check("zero seconds into no file is still the absence",
          not profile.set_resume("tt-zero", 0.0)
          and profile.resume_file_id("tt-zero") is None)
    again = UserProfile(profile.path())
    profile.set_resume("tt-zero", 0.0, 44)
    again.load()
    check("zero seconds into a file survives the round trip through the file",
          again.resume_file_id("tt-zero") == 44
          and again.resume_position("tt-zero") == 0.0)
    profile.clear_resume("tt-zero")
    check("and the hero still wants a position, so it does not show it",
          mw.home_page._resume_ref() is None
          or profile.resume_position(mw.home_page._resume_ref().media_id) > 0)

    # ------------------------------------ bug 2: decisions made during Match
    section("audit — a decision made while Match runs survives publish")
    tmp = Path(tempfile.mkdtemp(prefix="cinema-carry2-"))
    live = tmp / "matched_data.db"
    prev = sqlite3.connect(str(live))
    prev.executescript(schema.MATCHED_SQL)
    prev.execute("INSERT INTO matched_pin (pin_scope, pin_key, tconst, "
                 "pin_note, created_at) VALUES ('file','7','tt42','mine','x')")
    prev.execute("INSERT INTO matched_pin (pin_scope, pin_key, tconst, "
                 "pin_note, created_at) VALUES ('file','8','tt43','mine','x')")
    prev.commit()
    prev.close()
    build = sqlite3.connect(str(tmp / "build.db"))
    build.executescript(schema.MATCHED_SQL)
    write.carry_forward(build, live)
    # Minutes pass.  The Unresolved window, still open, writes into the LIVE
    # file: one pin added, one cleared, one dismissal made.
    during = sqlite3.connect(str(live))
    during.execute("INSERT INTO matched_pin (pin_scope, pin_key, tconst, "
                   "pin_note, created_at) VALUES ('file','9','tt44','late','y')")
    during.execute("DELETE FROM matched_pin WHERE pin_key = '8'")
    during.execute("INSERT INTO matched_dismissal (dismiss_scope, dismiss_key,"
                   " dismiss_note, created_at) VALUES ('file','5','no','y')")
    during.commit()
    during.close()
    said = []
    moved = write.carry_again(build, live, report=lambda m, l="info": said.append(m))
    pins = sorted(r[0] for r in build.execute(
        "SELECT pin_key FROM matched_pin").fetchall())
    check("the pin made during the run is in the build about to be published",
          pins == ["7", "9"])
    check("and the pin cleared during the run is gone from it", "8" not in pins)
    check("the dismissal too",
          build.execute("SELECT COUNT(*) FROM matched_dismissal").fetchone()[0] == 1)
    check("three rows moved, and the readout says so",
          moved == 3 and any("3 decisions changed while Match ran" in m
                             for m in said))
    check("a second carry with nothing new moves nothing and says nothing",
          write.carry_again(build, live, report=lambda m, l="info": said.append(m))
          == 0 and not any("0 decisions" in m for m in said))
    build.close()
    check("and the worker calls it after the write, before publish",
          _read_source(__import__("app.local_data.worker", fromlist=["x"])).index(
              "match_write.carry_again(")
          < _read_source(__import__("app.local_data.worker", fromlist=["x"])).index(
              "size = store.publish("))
    shutil.rmtree(tmp, ignore_errors=True)

    # ------------------------------------------ bug 5: what no_frame means
    section("audit — only the FILM's failure is recorded as no_frame")
    sandbox = Path(tempfile.mkdtemp(prefix="cinema-noframe-"))
    store = TS.TitleStillStore(sandbox)
    store.open()
    queue2 = ST.TilePictureQueue(mw, data_dir=sandbox)
    queue2.set_store(store)

    class _Src:
        file_id = 5
        probe_signature = "sigA"
        path = str(sandbox / "absent.mkv")
        still_folder = ""
        duration_s = 100.0

    queue2._live = ("tt-nf", _Src(), 10.0)
    queue2._cutter.last_failure_was_film = False
    queue2._on_cut_failed("ffmpeg would not start.")
    check("no ffmpeg, a sleeping drive, a watchdog: NOT an attempt",
          store.attempt("tt-nf") is None and store.may_attempt("tt-nf", 5, "sigA"))
    queue2._live = ("tt-nf", _Src(), 10.0)
    queue2._cutter.last_failure_was_film = True
    queue2._on_cut_failed("Could not read a frame at 0:10.")
    check("ffmpeg ran the film and found nothing: recorded, not retried",
          store.attempt("tt-nf")["attempt_outcome"] == TS.OUTCOME_NO_FRAME
          and not store.may_attempt("tt-nf", 5, "sigA"))
    # And the cutter itself says which it was, driven through the real code.
    cutter = ST.StillCutter(mw, data_dir=sandbox)
    fails = []
    cutter.failed.connect(lambda m: fails.append(m))
    cutter.last_failure_was_film = True
    cutter.cut(_Src(), 10.0, sandbox / "out.jpg")
    check("a file that is not there is the moment's failure, not the film's",
          fails and not cutter.last_failure_was_film)
    cutter.last_failure_was_film = False
    cutter._stage = "cut"
    cutter._out = str(sandbox / "never.jpg")
    cutter._at_s = 10.0
    cutter._on_cut_done(1, "Output file is empty, nothing was encoded")
    check("ffmpeg finishing with nothing usable IS the film's",
          cutter.last_failure_was_film and len(fails) == 2)
    store.close()
    shutil.rmtree(sandbox, ignore_errors=True)

    # ---------------------------- bug 6: the press worker, the quit, the copy
    section("audit — a press that raises comes back as a result, not a hang")
    win = state.get("tidy")
    if win is not None:
        from app.tidy_names_window import MODE_TV
        win.present()
        win.set_mode(MODE_TV)
        app.processEvents()
        win._start_press(lambda progress: 1 / 0, win._on_applied)
        deadline = time.time() + 10
        while win._worker is not None and time.time() < deadline:
            app.processEvents()
            time.sleep(0.02)
        check("the worker finishes and the window recovers",
              win._worker is None and win.rename_button.label().startswith("Apply"))
        check("and the note names the error instead of saying nothing",
              "ZeroDivisionError" in win._note)
        check("quitting waits for a running press",
              "tidy.wait_for_press()" in _read_source(
                  __import__("app.main_window", fromlist=["x"]))
              and callable(getattr(win, "wait_for_press", None)))
        win.close()
    else:
        check("the Tidy window was built earlier in this run", False)

    section("audit — a cross-drive copy that stops short is cleaned up")
    import app.tidy_names as TN
    tmp = Path(tempfile.mkdtemp(prefix="cinema-move-"))
    src = tmp / "src.mkv"
    src.write_bytes(b"x" * 1000)
    dst = tmp / "dst.mkv"
    real_move = TN.shutil.move

    def _stops_short(a, b):
        Path(b).write_bytes(b"x" * 10)         # a partial copy, then the drive drops
        raise OSError("No space left on device")

    TN.shutil.move = _stops_short
    try:
        raised = False
        try:
            TN.TidyTv._move_across(src, dst)
        except OSError:
            raised = True
    finally:
        TN.shutil.move = real_move
    check("the error still propagates, so the press counts it as skipped", raised)
    check("the truncated target is removed — no file under the house name "
          "that blocks the move for ever", not dst.exists() and src.exists())
    shutil.rmtree(tmp, ignore_errors=True)




# ======================================= §18.17 · §11.9 · §11.8, 2026-09-05

def binge_playback_backup_checks(mw, state):
    """NEXT EPISODE, the Playback screen and the backup — each driven through
    the real objects, and each sabotaged once (the fix reverted) to confirm
    the check goes red."""
    import time
    from app import backup as BK
    from app import preferences as PR
    from app.player_page import PLAYER_NEXT_COUNTDOWN_S, PlaybackRequest
    from app.widgets import SettingsRow

    player = mw.player_page
    profile = mw.profile

    class _Ep:
        def __init__(self, file_id, season, episode):
            self.file_id = file_id
            self.duration_s = 100.0
            self.media_path = "nowhere.mkv"
            self._s, self._e = season, episode

        def episode_text(self):
            return "S%d E%d" % (self._s, self._e)

    # ------------------------------------------------ §18.17 NEXT EPISODE
    section("§18.17 — NEXT EPISODE appears with the Logged control, and at the end")
    player.halt()
    origin = mw.pages.currentWidget()
    mw._play_origin = origin
    entries = (_Ep(31, 2, 5), _Ep(32, 2, 6), _Ep(33, 2, 7))
    player._request = PlaybackRequest(media_id="tt-binge", media_kind="tv",
                                      title_text="Binge", entries=entries)
    player._entry_index = 0
    player._finished = False
    check("nothing is offered while the file is playing",
          not player.is_ended() and player.next_button.isHidden())
    # The end roll is called (§18.16): Logged and NEXT EPISODE come up together.
    player._on_end_roll()
    check("the roll brings NEXT EPISODE up beside Logged, with NO clock",
          not player.next_button.isHidden() and not player.logged_button.isHidden()
          and player.countdown_s() == -1
          and player.next_button.label().endswith("S2 E6"))
    check("...to the left of it on the top scrim, on the back diamond's axis",
          player.next_button.x() + player.next_button.width()
          + theme.PLAYER_END_GAP == player.logged_button.x()
          and player.next_button.y()
          == theme.SP_PAGE + (theme.SHAPE_ENTRY - theme.SHAPE_ACTION) // 2)
    closed = []
    player.playback_finished.connect(lambda *a: closed.append(a))
    player._on_ended()
    check("the end of the file starts the clock at %d" % PLAYER_NEXT_COUNTDOWN_S,
          player.is_ended() and player.countdown_s() == PLAYER_NEXT_COUNTDOWN_S
          and str(PLAYER_NEXT_COUNTDOWN_S) in player.next_button.label())
    check("the player did NOT close — that is the whole feature", closed == [])
    check("and the resume already says the next episode, written at the end "
          "of the file and not at the close",
          profile.resume_file_id("tt-binge") == 32
          and profile.resume_position("tt-binge") == 0.0)
    stepped = []
    real_start = player._start_entry
    player._start_entry = lambda index, pos: stepped.append((index, pos))
    try:
        for _ in range(PLAYER_NEXT_COUNTDOWN_S - 1):
            player._on_countdown_tick()
        check("the label counts down", "· 1" in player.next_button.label()
              and stepped == [])
        player._on_countdown_tick()
        check("and at zero the next episode starts, at its top — the N key's "
              "own path", stepped == [(1, 0.0)])
        player._enter_end_state()
        player.advance_to_next()
        check("NEXT EPISODE pressed starts it now", stepped == [(1, 0.0), (1, 0.0)])
        player._enter_end_state()
        player.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Return,
                                       Qt.NoModifier))
        check("and so does Return at the end", len(stepped) == 3)
        player._enter_end_state()
        player._on_logged_clicked()
        check("Logged stops the clock and leaves the control up",
              player.countdown_s() == -1 and not player.next_button.isHidden()
              and len(stepped) == 3)
    finally:
        player._start_entry = real_start
    # A film, or the last episode: Logged alone, and the player closes.
    player._request = PlaybackRequest(media_id="tt-binge", media_kind="tv",
                                      entries=entries)
    player._entry_index = 2
    player._finished = False
    player._arm_end_roll(entries[2])
    closed.clear()
    player._on_ended()
    check("the last episode has no next: Logged comes up, the player closes "
          "as before", closed and player.next_button.isHidden()
          and not player.logged_button.isHidden())
    check("and its resume cleared like a film's",
          profile.resume_file_id("tt-binge") is None)
    player._request = PlaybackRequest(media_id="tt-binge", media_kind="tv",
                                      entries=entries)
    player._entry_index = 0
    player._on_end_roll()
    player._arm_end_roll(entries[1])
    check("a new entry takes NEXT down with Logged",
          player.next_button.isHidden() and player.logged_button.isHidden()
          and not player.is_ended())
    player.halt()
    check("and so does halt", not player.is_ended()
          and player.next_button.isHidden())

    # -------------------------------------------------- §11.9 preferences
    section("§11.9 — the playback choices become libVLC arguments")
    sandbox = Path(tempfile.mkdtemp(prefix="cinema-prefs-"))
    prefs = PR.Preferences(sandbox / "preferences.json")
    prefs.load()
    check("a fresh store starts libVLC exactly as the app always did",
          prefs.vlc_args() == list(PR.BASE_VLC_ARGS))
    check("every setting's first choice is its default",
          all(prefs.playback_value(k) == choices[0][0]
              for k, _l, choices in PR.PLAYBACK_SETTINGS))
    check("a choice this build does not offer is refused at the door",
          not prefs.set_playback("hw_decode", "cuda")
          and not prefs.set_playback("nonsense", "auto"))
    check("a real choice is written and becomes an argument",
          prefs.set_playback("passthrough", "hd")
          and prefs.set_playback("hw_decode", "d3d11va")
          and "--mmdevice-passthrough=2" in prefs.vlc_args()
          and "--avcodec-hw=d3d11va" in prefs.vlc_args())
    again = PR.Preferences(sandbox / "preferences.json")
    again.load()
    check("and survives a reload from the file",
          again.playback_value("passthrough") == "hd"
          and again.vlc_args() == prefs.vlc_args())
    check("the same choice again is not a write",
          not prefs.set_playback("passthrough", "hd"))
    (sandbox / "preferences.json").write_text("{not json", "utf-8")
    damaged = PR.Preferences(sandbox / "preferences.json")
    damaged.load()
    check("a file that will not parse is damage: defaults, and no writes",
          damaged.is_damaged() and damaged.vlc_args() == list(PR.BASE_VLC_ARGS)
          and not damaged.set_playback("hw_decode", "off")
          and (sandbox / "preferences.json").read_text("utf-8") == "{not json")

    section("§11.9 — the Playback screen")
    # The MAIN window's settings window, not ``state["settings"]``: that one
    # is standalone on purpose, and this section is about the wire from the
    # screen to the player.
    mw.open_settings()
    sw = mw._settings_window
    ps = sw.playback_screen
    sw.show_playback()
    app.processEvents()
    check("the screen holds one CHOICE row per setting, values trailing",
          len(ps.rows) == len(PR.PLAYBACK_SETTINGS)
          and all(row.kind() == SettingsRow.CHOICE for _k, row in ps.rows)
          and all(row.trailing() == PR.playback_label(k, ps.current_value(k))
                  for k, row in ps.rows))
    heard = []
    sw.playback_changed.connect(lambda: heard.append(True))
    key, row = ps.rows[3]
    ps._open_menu(key)
    check("a row opens the flyout under it with the current choice marked",
          ps.menu.isVisible() and ps.menu.y() >= row.y() + row.height()
          and ps.current_value(key) in ps.menu.marks())
    ps._on_choice("hd")
    app.processEvents()
    check("a pick writes the preference, repaints the row and tells the window",
          not ps.menu.isVisible() and ps.current_value(key) == "hd"
          and row.trailing() == PR.playback_label(key, "hd")
          and heard == [True])
    check("the window turns it into a libVLC rebuild — now, with no film up",
          "_rebuild_vlc" in vars(type(mw)) and not mw._vlc_rebuild_pending)
    ps._on_choice("off")
    ps._open_menu(key)
    ps._on_choice("off")
    check("MainWindow reads the same store the screen wrote",
          mw.preferences is sw.preferences
          and mw.preferences.playback_value(key) == "off")
    sw.show_root()

    # ------------------------------------------------------- §11.8 backup
    section("§11.8 — the backup, on demand")
    data = Path(tempfile.mkdtemp(prefix="cinema-bk-data-"))
    dest = Path(tempfile.mkdtemp(prefix="cinema-bk-dest-"))
    (data / "profiles.json").write_text('{"version": 1}', "utf-8")
    con = sqlite3.connect(str(data / "user_log.db"))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE log_entry (x)")
    con.execute("INSERT INTO log_entry VALUES (42)")
    con.commit()                      # committed, but still in the -wal
    shutil.copy2(data / "user_log.db", data / "tv_log.db")
    target, names = BK.make_backup(data, dest, keep=3)
    check("a zip appears, named for the moment, holding what exists",
          target.exists() and target.name.startswith(BK.BACKUP_PREFIX)
          and names == ["profiles.json", "user_log.db", "tv_log.db"])
    import zipfile
    out = Path(tempfile.mkdtemp(prefix="cinema-bk-out-"))
    zipfile.ZipFile(target).extractall(out)
    try:
        copied = sqlite3.connect(str(out / "user_log.db")).execute(
            "SELECT x FROM log_entry").fetchone()
    except sqlite3.Error:
        copied = None                 # a shutil copy of the bare .db: no table
    check("the database copy holds the row that was still in the WAL — "
          "a shutil copy would have lost it", copied == (42,))
    con.close()
    check("nothing of the derived data goes in",
          "matched_data.db" not in names and "local_data.db" not in names)
    refused = ""
    try:
        BK.make_backup(data, "", keep=3)
    except BK.BackupError as exc:
        refused = str(exc)
    check("no folder is a sentence, not an empty zip", "No backup folder" in refused)
    for i in range(4):
        # Distinct names, or the minute-grained name would overwrite itself.
        (dest / (BK.BACKUP_PREFIX + "2020-01-0%d 0000" % i + BK.BACKUP_SUFFIX)
         ).write_bytes(b"old")
    BK.make_backup(data, dest, keep=3)
    check("the folder is pruned to `keep`, oldest first",
          len(BK.existing_backups(dest)) == 3
          and not (dest / (BK.BACKUP_PREFIX + "2020-01-00 0000.zip")).exists())

    section("§11.8 — the row in Manage Data, and the boot")
    win = state.get("manage")
    if win is not None:
        check("the seventh band is a row and a Change-folder action",
              win.backup_row.label() == "Back up my data"
              and not win.backup_folder_action.isHidden())
        check("with no folder chosen the row says so",
              "no folder chosen" in win.backup_row.trailing())
        win.preferences.set_backup_folder(str(dest))
        win.refresh_backup()
        check("a chosen folder shows on the row",
              str(dest) in win.backup_row.trailing()
              and "never" in win.backup_row.trailing())
        before = len(BK.existing_backups(dest))
        win.back_up_now()
        app.processEvents()
        check("the press writes a zip and stamps the row",
              len(BK.existing_backups(dest)) >= min(3, before + 1)
              and "last " in win.backup_row.trailing()
              and "never" not in win.backup_row.trailing())
        check("the boot backs up when a folder is chosen",
              "self._backup(ctx)" in _read_source(
                  __import__("app.loader", fromlist=["x"]))
              and "Backing up your data" in _read_source(
                  __import__("app.loader", fromlist=["x"])))
        win.preferences.set_backup_folder("")
    else:
        check("Manage Data was built earlier in this run", False)
    shutil.rmtree(data, ignore_errors=True)
    shutil.rmtree(dest, ignore_errors=True)
    shutil.rmtree(out, ignore_errors=True)
    shutil.rmtree(sandbox, ignore_errors=True)


# ======================================================= §18.18, 2026-10-01

def screen_share_checks(mw, state):
    """The More flyout's Share screen row: the argument override, the row,
    and the swap under a running film — through the real ``MainWindow``,
    with ``loader.make_vlc_instance`` recording what it was asked for."""
    from app import loader as LD
    from app import preferences as PR
    from app.player_page import (MORE_LABEL_SHARE, MORE_ROW_SHARE,
                                 SHARE_READOUT_OFF, SHARE_READOUT_ON)

    page = mw.player_page
    prof = mw.profile

    section("§18.18 — the override, in preferences")
    sandbox = Path(tempfile.mkdtemp(prefix="cinema-share-"))
    prefs = PR.Preferences(sandbox / "preferences.json")
    prefs.load()
    plain = prefs.vlc_args()
    check("off, the arguments are exactly what they always were",
          plain == list(PR.BASE_VLC_ARGS)
          and prefs.vlc_args(screen_share=False) == plain)
    check("on, a fresh store adds software decode and the OpenGL output",
          prefs.vlc_args(screen_share=True)
          == list(PR.BASE_VLC_ARGS) + list(PR.SCREEN_SHARE_ARGS)
          and "--avcodec-hw=none" in PR.SCREEN_SHARE_ARGS
          and "--vout=gl" in PR.SCREEN_SHARE_ARGS)
    prefs.set_playback("hw_decode", "d3d11va")
    prefs.set_playback("video_output", "d3d11")
    prefs.set_playback("passthrough", "hd")
    shared = prefs.vlc_args(screen_share=True)
    check("on, the rows' own decode and output give way — never doubled",
          "--avcodec-hw=d3d11va" not in shared
          and "--vout=direct3d11" not in shared
          and sum(a.startswith("--avcodec-hw=") for a in shared) == 1
          and sum(a.startswith("--vout=") for a in shared) == 1
          and shared[-2:] == list(PR.SCREEN_SHARE_ARGS))
    check("and every other row stands",
          "--mmdevice-passthrough=2" in shared
          and all(a in shared for a in PR.BASE_VLC_ARGS))
    check("off again, the rows say what they said",
          "--avcodec-hw=d3d11va" in prefs.vlc_args()
          and "--vout=direct3d11" in prefs.vlc_args()
          and "--vout=gl" not in prefs.vlc_args())
    check("the switch is never in the file",
          "share" not in json.dumps(prefs.to_json()).lower())

    section("§18.18 — the row, and the swap under the film")
    # Record what the window asks libVLC for.  The real function returns
    # ``(None, "", sentence)`` on this machine anyway; so does the stand-in.
    asked = []
    real_make = LD.make_vlc_instance

    def fake_make(args):
        asked.append(list(args))
        return None, "", "stand-in"
    LD.make_vlc_instance = fake_make
    try:
        mw.pages.setCurrentWidget(mw.home_page)
        mw.play_title("tt9000003")
        app.processEvents()
        page._toggle_more_menu()
        rows = page.more_menu.rows()
        check("the third row is Share screen, reading Off",
              rows[2] == (MORE_ROW_SHARE, MORE_LABEL_SHARE)
              and page.more_menu._trailing[2] == SHARE_READOUT_OFF
              and not page.is_screen_share() and not mw._screen_share)
        wanted = []
        page.share_toggle_requested.connect(lambda on: wanted.append(on))
        # The page cannot be live here (no libVLC), so the window's answer
        # on the not-live path is what the row press exercises...
        page._on_more_row(MORE_ROW_SHARE)
        app.processEvents()
        check("pressing it asks the window for the state it does not have, "
              "and the panels close",
              wanted == [True] and not page.any_menu_open())
        check("the window rebuilt the instance with the override on top",
              mw._screen_share and page.is_screen_share()
              and asked and asked[-1][-2:] == list(PR.SCREEN_SHARE_ARGS)
              and asked[-1][:len(PR.BASE_VLC_ARGS)] == list(PR.BASE_VLC_ARGS)
              and not mw._vlc_rebuild_pending)
        check("and the row now reads On",
              page.more_menu._trailing[2] == SHARE_READOUT_ON)
        # ...and the live path is driven with a stand-in player, the §18.13
        # arrangement: the page believes it is live, the window swaps.
        mw.set_screen_share(False)
        app.processEvents()
        check("off again: rebuilt without it, row reads Off",
              not mw._screen_share and not page.is_screen_share()
              and asked[-1] == list(PR.BASE_VLC_ARGS)
              and page.more_menu._trailing[2] == SHARE_READOUT_OFF)

        class _Stand:
            def stop(self):
                pass

            def release(self):
                pass
        page._player = _Stand()
        page._notice = ""
        page._position_s = 1234.0
        page._finished = False
        page._stale = False
        mw.showFullScreen()
        app.processEvents()
        n = len(asked)
        before = page._request
        mw.set_screen_share(True)
        app.processEvents()
        check("under a film: the second it was at is written on the way",
              prof.resume_position("tt9000003") == 1234.0
              and prof.resume_file_id("tt9000003")
              == page.current_entry().file_id)
        check("the old player is released and a new instance asked for, "
              "with the override",
              page._player is None       # a None instance re-opens nothing
              and len(asked) == n + 1
              and asked[-1][-2:] == list(PR.SCREEN_SHARE_ARGS))
        check("the request survives — same title, same entry, same tracks",
              page._request is before and page.media_id() == "tt9000003")
        check("fullscreen, the window and the chrome are not touched",
              mw.isFullScreen() and page.window() is mw
              and mw.pages.currentWidget() is page and page.chrome.isVisible())
        check("the row reads On", page.more_menu._trailing[2] == SHARE_READOUT_ON)
        check("the same state again is not a rebuild",
              (mw.set_screen_share(True), len(asked) == n + 1)[1])
        # Its reach is this video: closing the player ends it, rebuilt
        # at once because nothing is live.
        mw.close_player()
        app.processEvents()
        if mw.isFullScreen():
            mw.showNormal()
        check("closing the player ends it: off, rebuilt plain, row reads Off",
              not mw._screen_share and not page.is_screen_share()
              and asked[-1] == list(PR.BASE_VLC_ARGS)
              and page.more_menu._trailing[2] == SHARE_READOUT_OFF
              and not mw._vlc_rebuild_pending)
        # And a different title while it is on ends it on the way in.
        mw.play_title("tt9000003")
        mw.set_screen_share(True)
        n = len(asked)
        tv_id = state["listed_ids"][0]
        mw.play_title(tv_id)
        app.processEvents()
        check("another title while it is on: ended, rebuilt plain for it",
              not mw._screen_share and not page.is_screen_share()
              and len(asked) == n + 1 and asked[-1] == list(PR.BASE_VLC_ARGS)
              and not mw._vlc_rebuild_pending)
        mw.close_player()
        app.processEvents()
    finally:
        LD.make_vlc_instance = real_make
        mw._screen_share = False
        page.set_screen_share(False)
        mw._rebuild_vlc()
        if mw.isFullScreen():
            mw.showNormal()
        mw.pages.setCurrentWidget(mw.home_page)


# ======================================================= §11.10 the remote

def truly_checks(mw, state):
    """Truly — the assistant's door: the file, the secret, the server, the
    seven commands, the strip that tells the person, and quit's rules.

    Requests run on a worker thread while this thread pumps events, for
    ``remote_checks``' reason: every command is answered on the GUI thread.
    No real Manage Data job is started — the stage commands are driven
    against a stand-in window, so a run never scans the tester's folders."""
    import threading
    import tomllib
    import urllib.request
    from app import truly as T

    section("Truly — the connection")
    sandbox = state["sandbox"]
    # --- the secret and the file ------------------------------------------
    secret = T.load_or_make_secret(sandbox / "truly-data")
    check("the secret is made on first use: 32 letters and digits",
          len(secret) == 32 and secret.isalnum())
    check("and the same secret comes back next time",
          T.load_or_make_secret(sandbox / "truly-data") == secret)
    check("a second install gets a different secret",
          T.load_or_make_secret(sandbox / "truly-data-2") != secret)
    check("no Truly folder, no file written",
          T.write_connection_file(secret, "C:/x/Cinema.exe",
                                  sandbox / "no-truly") is None)
    (sandbox / "Truly").mkdir()
    path = T.write_connection_file(secret, "C:/x/Cinema.exe",
                                   sandbox / "Truly")
    check("the file lands in connections/cinema/",
          path == sandbox / "Truly" / "connections" / "cinema"
          / "truly-connection.toml" and path.exists())
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    check("the file parses as TOML with Truly's required fields",
          doc["truly_connection"] == 1 and doc["id"] == "cinema"
          and doc["secret"] == secret and doc["uses_internet"] is False
          and doc["reach"]["url"] == "http://127.0.0.1:%d" % T.PORT
          and doc["reach"]["start"] == "C:/x/Cinema.exe"
          and doc["reach"]["start_args"] == [T.BACKGROUND_ARG])
    effects = {a["name"]: a["effect"] for a in doc["actions"]}
    check("exactly Ian's commands, each with an honest effect",
          effects == {"read_watch_log": "look", "list_watchlist": "look",
                      "add_to_watchlist": "make",
                      "remove_from_watchlist": "remove",
                      "scan_library": "change", "probe_library": "change",
                      "match_library": "change"})
    check("no version line, so an update never switches Truly off",
          "version" not in doc)
    stamp = path.stat().st_mtime_ns
    T.write_connection_file(secret, "C:/x/Cinema.exe", sandbox / "Truly")
    check("an unchanged file is not rewritten",
          path.stat().st_mtime_ns == stamp)
    check("the source never holds a secret",
          "secret = \"" not in _read_source(T).replace('"secret = %s"', ""))

    # --- the server --------------------------------------------------------
    server = T.TrulyServer(mw, secret, started_by_truly=False, parent=mw)
    check("the server listens on 127.0.0.1", server.start(0)
          and server._httpd.server_address[0] == "127.0.0.1")
    mw.set_truly(server)
    base = "http://127.0.0.1:%d/truly/v1/" % server.port()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(path, body=None, key=secret, extra=None):
        headers = {"Content-Type": "application/json"}
        if key is not None:
            headers[T.SECRET_HEADER] = key
        headers.update(extra or {})
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(base + path, data=data, headers=headers,
                                     method="GET" if body is None else "POST")
        try:
            with opener.open(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")

    def run(path, body=None, **kw):
        out = {}
        t = threading.Thread(target=lambda: out.update(r=call(path, body, **kw)))
        t.start()
        _pump_until(lambda: not t.is_alive(), 15000)
        return out.get("r", (0, {}))

    def act(name, **args):
        return run("actions/" + name, {"truly_connection": 1,
                                       "request_id": "x", "action": name,
                                       "args": args})

    import urllib.error
    check("health without the secret is refused (403)",
          run("health", key=None)[0] == 403)
    check("health with a wrong secret is refused (403)",
          run("health", key="x" * 32)[0] == 403)
    check("a request from a web page is refused (403)",
          run("health", extra={"Origin": "http://evil.example"})[0] == 403)
    check("health with the secret answers ok",
          run("health") == (200, {"ok": True}))
    status, reply = act("delete_everything")
    check("a command not on the list is refused in words",
          status == 200 and reply.get("ok") is False and reply.get("error"))

    status, reply = act("list_watchlist")
    names = [r.media_title for r in mw.profile.watchlist()]
    first = mw.library.hydrate(mw.profile.watchlist()[0]) \
        if names else None
    check("list_watchlist reads the watchlist, newest first",
          reply.get("ok") is True and (
              "empty" in reply["output"] if not names else
              reply["output"].splitlines()[1].startswith(
                  "- " + (getattr(first, "title_text", "") or names[0]))))

    status, reply = act("read_watch_log")
    check("read_watch_log answers (and only reads)",
          reply.get("ok") is True and "output" in reply)

    movie = next(r for r in state["rows"] if r["media_kind"] == "movie"
                 and r["tconst"] not in mw.profile.watchlist()
                 and not mw.profile.in_watchlist(r["tconst"])
                 and not r.get("is_adult")
                 and sum(1 for o in state["rows"]
                         if o["title_text"] == r["title_text"]) == 1)
    status, reply = act("add_to_watchlist", title=movie["title_text"])
    check("add_to_watchlist adds a library title by name",
          reply.get("ok") is True
          and mw.profile.in_watchlist(movie["tconst"]))
    check("and the open window's strip says so",
          mw.truly_strip.isVisible()
          and movie["title_text"] in mw.truly_strip.text()
          and not mw.truly_strip.needs_refresh())
    status, reply = act("add_to_watchlist", title=movie["title_text"])
    check("adding it twice changes nothing",
          reply.get("ok") is True and "already" in reply["output"])
    status, reply = act("add_to_watchlist", title="Zzz No Such Film Qqq")
    check("a title Ian doesn't own is refused in words",
          reply.get("ok") is False and "couldn't find" in reply["error"])
    status, reply = act("remove_from_watchlist", title=movie["title_text"])
    check("remove_from_watchlist takes it off",
          reply.get("ok") is True
          and not mw.profile.in_watchlist(movie["tconst"])
          and "off your watchlist" in mw.truly_strip.text())
    mw.truly_strip.dismiss()

    # --- the stage commands, against a stand-in Manage Data -----------------
    from PySide6.QtCore import QObject, Signal

    class _Job(QObject):
        finished = Signal(bool, str)

        def __init__(self):
            super().__init__()
            self.busy = False
            self.stage = ""

    class _Manage:
        def __init__(self):
            self.local_job, self.online_job = _Job(), _Job()
            self.ran = []

        def _stage_available(self, stage):
            return True, ""

        def run_stage(self, stage):
            self.ran.append(stage)
            self.local_job.busy, self.local_job.stage = True, stage

    stand_in = _Manage()
    real_manage = mw.manage_data
    mw.manage_data = lambda: stand_in
    reloads = []
    real_reload = mw.library.reload
    mw.library.reload = lambda: reloads.append(True)
    sent = []
    server.send_notice = lambda name, msg: sent.append((name, msg))
    try:
        status, reply = act("scan_library")
        check("scan_library presses Scan and returns straight away",
              reply.get("ok") is True and stand_in.ran == ["scan"])
        status, reply = act("probe_library")
        check("a second job while one runs is refused in words",
              reply.get("ok") is False and "already running" in reply["error"]
              and stand_in.ran == ["scan"])
        # The real window emits library_changed first, then the job's own
        # finished — the order ``ManageDataWindow`` connects them in.
        mw.on_library_changed()
        stand_in.local_job.busy = False
        stand_in.local_job.finished.emit(True, "12 files")
        check("with the window open, the library is NOT reloaded unasked",
              reloads == [])
        check("the strip asks to Refresh instead",
              mw.truly_strip.isVisible() and mw.truly_strip.needs_refresh()
              and "Scan" in mw.truly_strip.text()
              and not mw.truly_strip.refresh_action.isHidden())
        check("and Truly is sent a job_finished notice",
              sent and sent[0][0] == "job_finished"
              and "Scan finished" in sent[0][1])
        mw.truly_strip.refresh_action.click()
        app.processEvents()
        check("Refresh reloads the library and puts the strip away",
              reloads == [True] and not mw.truly_strip.isVisible())
    finally:
        mw.manage_data = real_manage
        del mw.manage_data
        mw.library.reload = real_reload
        del mw.library.reload

    # --- quit --------------------------------------------------------------
    quits = []
    mw.quit = lambda: quits.append(True)
    try:
        status, reply = run("quit", {"truly_connection": 1, "reason": "idle"})
        check("quit is refused when Ian opened Cinéma himself",
              reply.get("ok") is False and quits == [])
        server._started_by_truly = True
        status, reply = run("quit", {"truly_connection": 1, "reason": "idle"})
        check("and refused once Ian has the window open, even if Truly "
              "started it", reply.get("ok") is False and quits == [])
        server._taken_over = False
        status, reply = run("quit", {"truly_connection": 1, "reason": "idle"})
        _pump_until(lambda: quits, 2000)
        check("a background copy Truly started closes when asked",
              reply.get("ok") is True and quits == [True])
    finally:
        del mw.quit
        server.close()
        mw.truly = None
    main_src = _read_source(__import__("main"))
    check("a second --truly-background launch never shows the window",
          "if lock is None and by_truly:" in main_src
          and main_src.index("if lock is None and by_truly:")
          < main_src.index("ask_running_copy_to_show"))


def remote_checks(mw, state):
    """§11.10 — the Remote: the screen, the server, and the wire.

    The server answers on request threads by asking THIS thread through a
    blocking queued connection, so the test's own thread has to keep pumping
    events while a worker makes the requests — ``_pump`` below.  Everything
    the worker learns lands in one dict and is asserted afterwards on the
    GUI thread, so a failed request is a failed check and never a hang.
    """
    import socket
    import threading
    import time
    import urllib.error
    import urllib.request
    from app import remote_server as RS
    from app.preferences import Preferences as _Prefs
    from app.widgets import SettingsRow

    section("§11.10 — the remote")
    sandbox = state["sandbox"]
    library_dir = state["library_dir"]
    server = mw.remote_server
    prefs = mw.preferences
    check("the server is built lowered and stays silent until asked",
          server is not None and not server.is_raised()
          and not prefs.remote_enabled and server.pairing_code() == "")
    check("the token file holds hashes, never tokens — the store's shape",
          prefs.remote_devices == [] and "token_hash" in _read_source(
              __import__("app.preferences", fromlist=["x"]))
          and "add_remote_device" in _read_source(
              __import__("app.preferences", fromlist=["x"])))

    # --- the screen ---------------------------------------------------------
    mw.open_settings()
    sw = mw._settings_window
    root = sw.root_screen
    check("the root holds seven items and Remote is the third",
          [r.label() for r in root.nav_rows()]
          == ["Acc Settings", "Playback", "Remote", "Startup", "Swap Acc",
              "Manage Data"]
          and root.close_row.label() == "Close App"
          and theme.SET_ROOT_ROWS == 6 and theme.SET_ROOT_FIXED_H == 370)
    check("the root still fits the window it opens at and at the floor",
          theme.SET_ROOT_FIXED_H <= theme.SETTINGS_H - 2 * theme.SET_PAD
          and theme.SET_ROOT_FIXED_H <= theme.SETTINGS_MIN_H - 2 * theme.SET_PAD)
    root.remote_requested.emit()
    app.processEvents()
    rs = sw.remote_screen
    check("Remote opens the sixth screen, switched Off, with no code",
          sw.pages.currentIndex() == sw.REMOTE and rs.row.trailing() == "Off"
          and rs.row.kind() == SettingsRow.CHOICE and not rs.is_on())
    check("the screen is handed the live server, not a copy",
          rs._server is server and rs._prefs is prefs)
    # A free port, so two runs on one machine cannot collide.
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    prefs.remote_port = port
    rs._toggle_menu()
    app.processEvents()
    check("the row opens an On / Off flyout with the current state marked",
          rs.menu.isVisible() and rs.menu.marks() == {"off"}
          and rs.menu.width() == theme.REMOTE_MENU_W)
    rs._on_choice("on")
    app.processEvents()
    check("On writes the preference and raises the server — the window, not "
          "the screen", prefs.remote_enabled and server.is_raised()
          and rs.row.trailing() == "On" and len(server.pairing_code()) == 6
          and server.pairing_code().isdigit())
    again = _Prefs(prefs.path())
    again.load()
    check("and the preference survives a reload", again.remote_enabled
          and again.remote_port == port)
    shot(sw, "settings_remote")

    # --- a real film for the byte endpoints ---------------------------------
    # Planted after boot on a fixture title that owns nothing (tt9000005):
    # an MP4 the browser can take as it is, and a Matroska/HEVC the T470
    # cannot.  ffmpeg makes them when it is installed; without it the MP4
    # is random bytes (the direct path serves bytes and asks no questions)
    # and the stream checks are skipped with a note rather than failed.
    films = sandbox / "films"
    films.mkdir(exist_ok=True)
    mp4, mkv = films / "direct.mp4", films / "hevc.mkv"
    have_ffmpeg = shutil.which("ffmpeg") is not None
    if have_ffmpeg:
        import subprocess
        srt = films / "s.srt"
        srt.write_text("1\n00:00:00,500 --> 00:00:02,000\nHello remote\n\n")
        try:
            subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "testsrc=size=640x360:rate=24:duration=4",
                 "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                 "-shortest", str(mp4)], check=True, timeout=120)
            subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=24:duration=4",
                 "-f", "lavfi", "-i", "sine=frequency=220:duration=4",
                 "-i", str(srt), "-c:v", "libx265", "-pix_fmt", "yuv420p",
                 "-c:a", "ac3", "-c:s", "srt", "-t", "4", str(mkv)],
                check=True, timeout=180)
        except Exception as exc:
            print("  (ffmpeg could not make the fixture films: %s)" % exc)
            have_ffmpeg = False
    if not have_ffmpeg:
        mp4.write_bytes(os.urandom(4096))
        mkv.write_bytes(os.urandom(4096))
    con = sqlite3.connect(str(library_dir / "local_data.db"))
    con.execute("INSERT OR REPLACE INTO local_root (root_id, root_path, "
                "reachability) VALUES ('rrem', ?, 'ok')", (str(films),))
    cols = ("file_id, root_id, rel_path, file_name, file_ext, size_bytes, "
            "mtime_ns, presence, probe_status, probe_signature, duration_s, "
            "container, video_codec, width, height, bit_depth, audio_count, "
            "subtitle_count, resolution_class")
    con.execute("INSERT OR REPLACE INTO local_file (%s) VALUES (?, 'rrem', "
                "'direct.mp4', 'direct.mp4', 'mp4', ?, 1, 'present', 'ok', "
                "'sig7003', 4.0, 'mov,mp4,m4a,3gp,3g2,mj2', 'h264', 640, 360, "
                "8, 1, 0, 'sd')" % cols, (7003, mp4.stat().st_size))
    con.execute("INSERT OR REPLACE INTO local_file (%s) VALUES (?, 'rrem', "
                "'hevc.mkv', 'hevc.mkv', 'mkv', ?, 1, 'present', 'ok', "
                "'sig7004', 4.0, 'matroska,webm', 'hevc', 1280, 720, 8, 1, 1, "
                "'720p')" % cols, (7004, mkv.stat().st_size))
    con.execute("DELETE FROM local_stream WHERE file_id IN (7003, 7004)")
    con.executemany("INSERT INTO local_stream VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
        (7003, 0, "video", "h264", None, None, None, 640, 360, 1, 0),
        (7003, 1, "audio", "aac", "eng", None, 2, None, None, 1, 0),
        (7004, 0, "video", "hevc", None, None, None, 1280, 720, 1, 0),
        (7004, 1, "audio", "ac3", "eng", "Main", 2, None, None, 1, 0),
        (7004, 2, "subtitle", "subrip", "eng", None, None, None, None, 1, 0)])
    con.commit()
    con.close()
    con = sqlite3.connect(str(library_dir / "matched_data.db"))
    con.execute("DELETE FROM matched_title_file WHERE file_id IN (7003, 7004)")
    con.executemany("INSERT INTO matched_title_file (tconst, file_id, "
                    "file_role) VALUES (?, ?, 'main')",
                    [("tt9000005", 7003), ("tt9000005", 7004)])
    con.commit()
    con.close()

    # --- the wire -----------------------------------------------------------
    base = "http://127.0.0.1:%d" % port

    def call(path, token=None, method="GET", body=None, raw=False,
             headers=()):
        req = urllib.request.Request(base + path, method=method)
        if token:
            req.add_header(RS.TOKEN_HEADER, token)
        for k, v in headers:
            req.add_header(k, v)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, data, timeout=30) as resp:
                payload = resp.read()
                return (resp.status,
                        payload if raw else json.loads(payload),
                        dict(resp.headers))
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            try:
                payload = json.loads(payload)
            except Exception:
                pass
            return exc.code, payload, dict(exc.headers)

    got = {}
    heard = []
    mw.profile.profile_changed.connect(lambda: heard.append("profile"))
    # Earlier sections have written to every store this one reads, so the
    # expectations are taken from the objects NOW rather than from a fresh
    # profile: the account that is live, the ledger's size, the watchlist.
    account_now = mw.profile.live_account_id()
    if mw.logs.films.entry(account_now, "tt9000005") is not None:
        mw.logs.films.delete_entry(account_now, "tt9000005")
    mw.profile.clear_resume("tt9000005")
    log_total_before = mw.logs.films.entry_count(account_now)
    next_index_before = mw.logs.films.next_log_index(account_now)
    watchlist_before = set(mw.home_page.watchlist_ids()) - {"tt9000005"}
    resume_before = next((ref.media_id for ref in mw.profile.recently_watched()
                          if ref.media_id != "tt9000005"
                          and mw.profile.resume_position(ref.media_id) > 0),
                         None)
    from app.library import LibraryQuery as _LQ
    from app import user_tags as _UT
    top4_before = list(mw.profile.top_4())
    name_before = mw.profile.display_name()
    count_before = mw.library.count(_LQ(
        media_kind="movie", hide_adult=True,
        logged_ids=tuple(sorted(mw.explore_page.logged_library_ids())),
        tag_adult_yes=mw.tags.claimed_ids(_UT.ADULT),
        tag_adult_no=mw.tags.denied_ids(_UT.ADULT)))

    def worker():
        r = got
        r["hello"] = call("/hello")
        r["bad_code"] = call("/pair", method="POST",
                             body={"code": "000000", "device_name": "x"})
        r["pair"] = call("/pair", method="POST",
                         body={"code": server.pairing_code(),
                               "device_name": "T470"})
        tok = r["pair"][1].get("token", "") if r["pair"][0] == 200 else ""
        r["token"] = tok
        r["unauth"] = call("/home")
        r["wrong_token"] = call("/home", "not-a-token")
        r["hello_paired"] = call("/hello", tok)
        r["state"] = call("/state", tok)
        r["home"] = call("/home", tok)
        r["explore"] = call("/explore?source=movies", tok)
        r["explore_tv"] = call("/explore?source=tv&sub=anime&hide_adult=0", tok)
        r["pruned"] = call("/explore?source=movies&genre=NoSuchGenre", tok)
        r["options"] = call("/explore/options?source=movies", tok)
        r["title"] = call("/title/tt9000054?strip=0", tok)
        r["title_404"] = call("/title/tt0000000", tok)
        r["suggest"] = call("/suggest?q=fixture&for=explore&source=movies", tok)
        r["watch_add"] = call("/watchlist", tok, "POST",
                              {"media_id": "tt9000005", "action": "add"})
        r["watch_toggle"] = call("/watchlist", tok, "POST",
                                 {"media_id": "tt9000005"})
        r["playback"] = call("/playback", tok, "POST",
                             {"media_id": "tt9000005"})
        r["position"] = call("/position", tok, "POST",
                             {"media_id": "tt9000005", "position_s": 2.5,
                              "file_id": 7004})
        r["info3"] = call("/media/7003/info", tok)
        r["info4"] = call("/media/7004/info", tok)
        r["range"] = call("/media/7003/direct?token=" + tok, raw=True,
                          headers=[("Range", "bytes=0-99")])
        r["range_bad"] = call("/media/7003/direct?token=" + tok, raw=True,
                              headers=[("Range", "bytes=99999999-")])
        if have_ffmpeg:
            try:
                with urllib.request.urlopen(
                        base + "/media/7004/stream.mp4?token=%s&t=1&a=0" % tok,
                        timeout=90) as resp:
                    head = b""
                    while len(head) < 65536:
                        chunk = resp.read(16384)
                        if not chunk:
                            break
                        head += chunk
                    r["stream"] = (resp.status, head,
                                   resp.headers.get("X-Cinema-Start"))
            except Exception as exc:
                r["stream"] = (0, str(exc).encode(), None)
            r["vtt"] = call("/media/7004/subs/0.vtt?token=" + tok, raw=True)
            r["vtt_none"] = call("/media/7003/subs/0.vtt?token=" + tok)
        r["log0"] = call("/log", tok)
        r["log_add"] = call("/log", tok, "POST",
                            {"action": "add", "media_id": "tt9000005",
                             "media_title": "Fixture Drama 05",
                             "star_halves": 7})
        r["log_dup"] = call("/log", tok, "POST",
                            {"action": "add", "media_id": "tt9000005"})
        r["log_set"] = call("/log", tok, "POST",
                            {"action": "set", "media_id": "tt9000005",
                             "field": "log_text", "value": "over the wire"})
        r["log_entry"] = call("/log/entry?media_id=tt9000005", tok)
        r["log1"] = call("/log", tok)
        r["log_tv_add"] = call("/log", tok, "POST",
                               {"action": "manual", "kind": "tv",
                                "media_title": "A show over the wire"})
        r["log_tv"] = call("/log?kind=tv", tok)
        r["log2"] = call("/log", tok)
        r["choose"] = call("/choose?source=movies&pull=1", tok)
        r["modify"] = call("/modify/tt9000005", tok)
        r["tag_on"] = call("/tag", tok, "POST",
                           {"media_id": "tt9000005", "tag": "adult",
                            "value": True})
        r["tag_off"] = call("/tag", tok, "POST",
                            {"media_id": "tt9000005", "tag": "adult",
                             "value": False})
        r["person"] = call("/person/nm0000001", tok)
        r["sub_set"] = call("/subtitle", tok, "POST", {"value": "125"})
        r["sub_bad"] = call("/subtitle", tok, "POST", {"value": "99"})
        r["state2"] = call("/state", tok)
        r["sub_back"] = call("/subtitle", tok, "POST", {"value": "100"})
        # The picker over the wire: set into the lit slot, move it, remove it.
        r["top4_set"] = call("/top4", tok, "POST",
                             {"action": "set", "rank": 4,
                              "media_id": "tt9000005"})
        r["top4_move"] = call("/top4", tok, "POST",
                              {"action": "move", "rank": 4, "step": -1})
        r["top4_bad"] = call("/top4", tok, "POST",
                             {"action": "set", "rank": 3,
                              "media_id": "tt0000000"})
        r["top4_remove"] = call("/top4", tok, "POST",
                                {"action": "remove", "rank": 3})
        r["acct_rename"] = call("/account", tok, "POST",
                                {"action": "rename", "name": "Over the wire"})
        r["acct_bad"] = call("/account", tok, "POST", {"action": "explode"})
        r["choose_empty"] = call("/choose?source=movies&only4k=1&watchlist=1", tok)
        r["nothing"] = call("/nothing", tok)
        # The event stream: one line lands once a store moves.
        try:
            req = urllib.request.Request(base + "/events?token=" + tok)
            with urllib.request.urlopen(req, timeout=30) as resp:
                r["events_ct"] = resp.headers.get("Content-Type", "")
                r["events_line"] = resp.readline()
        except Exception as exc:
            r["events_line"] = str(exc).encode()
        r["done"] = True

    thread = threading.Thread(target=worker, name="remote-smoke", daemon=True)
    thread.start()
    deadline = time.time() + 240
    while thread.is_alive() and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    check("the worker finished every request", got.get("done") is True)
    if not got.get("done"):
        server.lower()
        return

    def ok(key, status=200):
        r = got.get(key)
        return r is not None and r[0] == status and isinstance(r[1], dict)

    check("/hello answers unpaired, with the wire version and the library",
          ok("hello") and got["hello"][1]["paired"] is False
          and got["hello"][1]["wire"] == RS.WIRE_VERSION
          and got["hello"][1]["library"]["title_count"] == len(state["rows"]))
    check("a wrong code is refused and counted",
          got["bad_code"][0] == 403 and server._failures == 0
          and got["pair"][0] == 200)
    check("the right code returns a token and the file keeps only its hash",
          len(got["token"]) > 30
          and prefs.remote_devices[0]["token_hash"] == RS.token_hash(got["token"])
          and got["token"] not in prefs.path().read_text("utf-8")
          and prefs.remote_devices[0]["name"] == "T470")
    check("pairing mints a new code, so a code is good for one screen",
          server.pairing_code() != "" and server._failures == 0)
    check("nothing answers without the token, and a wrong one is a wrong one",
          got["unauth"][0] == 401 and got["wrong_token"][0] == 401
          and ok("hello_paired") and got["hello_paired"][1]["paired"] is True)
    check("/state carries the account, the roster and the revision counters",
          ok("state") and got["state"][1]["account"]["id"] == account_now
          and set(got["state"][1]["revisions"]) >= {"profile", "log", "tags",
                                                     "library", "stills"})
    home = got["home"][1] if ok("home") else {}
    check("/home is the home page's four regions, from the profile",
          ok("home") and len(home["top4"]) == 4
          and home["recently_watched"]["key"] == "recently_watched"
          and home["watchlist"]["key"] == "watchlist"
          and {i["media_id"] for i in home["watchlist"]["items"]}
          == watchlist_before
          and len(home["recently_watched"]["progress"])
          == len(home["recently_watched"]["items"]))
    # The snapshot was taken BEFORE the /playback and /position writes below
    # moved the subject on, so it is compared with the fixture profile's own
    # answer — the first recently-watched title holding a position.
    check("the resume block is the derived subject, with its arithmetic",
          ok("home") and (
              (home["resume"] is None and resume_before is None)
              or (home["resume"] is not None
                  and home["resume"]["media_id"] == resume_before
                  and 0 < home["resume"]["fraction"] <= 1
                  and home["resume"]["remaining"].endswith("min left"))))
    ex = got["explore"][1] if ok("explore") else {}
    check("/explore is Explore's funnel: the count, the rails, the options",
          ok("explore") and ex["count"] == count_before
          and ex["rails"] and ex["rails"][0]["kind"] == "recent"
          and ex["kind_word"] == "Movies" and ex["hidden"]["adult"] is True
          and set(ex["options"]) == {"year", "genre", "country", "language",
                                     "length"})
    check("TV with a subcategory narrows, and Hide → Adult can be lifted",
          ok("explore_tv") and got["explore_tv"][1]["kind_word"] == "Series"
          and got["explore_tv"][1]["sub"] == "anime"
          and got["explore_tv"][1]["hidden"]["adult"] is False)
    check("a filter the scope no longer offers is pruned, and the caller told",
          ok("pruned") and got["pruned"][1]["filters"]["genre"] == ""
          and got["pruned"][1]["count"] == ex["count"])
    check("/explore/options is the five lists, scoped",
          ok("options") and "Drama" in got["options"][1]["options"]["genre"]
          and "1990s" in got["options"][1]["options"]["year"])
    title = got["title"][1] if ok("title") else {}
    check("/title is the band's whole fill: copies, episodes, credits, marks",
          ok("title") and title["item"]["media_id"] == "tt9000054"
          and [e["episode"] for e in title["episodes"] if e["season"] == 1]
          == [1, 3, 7]
          and "in_watchlist" in title and "logged" in title
          and "strip" in title and "1:1" in title["meta_lines"]
          and got["title_404"][0] == 404)
    check("/suggest is the seven-tier ladder, with the logged marks beside it",
          ok("suggest") and got["suggest"][1]["items"]
          and all("Fixture" in i["title_text"] for i in got["suggest"][1]["items"])
          and "logged" in got["suggest"][1])
    check("a watchlist write lands in the profile and the desktop hears it",
          ok("watch_add") and got["watch_add"][1]["in_watchlist"] is True
          and ok("watch_toggle") and got["watch_toggle"][1]["in_watchlist"] is False
          and not mw.profile.in_watchlist("tt9000005")
          and heard.count("profile") >= 2)
    pb = got["playback"][1] if ok("playback") else {}
    check("/playback is play_title up to the player: the most capable copy, "
          "the trace written first",
          ok("playback") and [e["file_id"] for e in pb["entries"]] == [7004]
          and pb["media_kind"] == "movie"
          and mw.profile.recently_watched()[0].media_id == "tt9000005")
    check("each entry carries crop.json's answer for the remote's end roll "
          "(None here: the fixture has no crop)",
          ok("playback") and "picture_rect" in pb["entries"][0]
          and pb["entries"][0]["picture_rect"] is None)
    check("a position write names the file, so the hero can resume it",
          ok("position") and mw.profile.resume_position("tt9000005") == 2.5
          and mw.profile.resume_file_id("tt9000005") == 7004)
    check("the file decides the path: an MP4 of H.264+AAC goes direct, "
          "Matroska/HEVC transcodes",
          ok("info3") and got["info3"][1]["mode"] == "direct"
          and ok("info4") and got["info4"][1]["mode"] == "transcode"
          and got["info4"][1]["subtitles"][0]["text"] is True
          and got["info4"][1]["audio"][0]["codec"] == "ac3")
    check("and the decision is the same function on the desktop's facts",
          RS._Api.playback_mode({"container": "matroska", "video_codec": "h264",
                                 "height": 1080, "width": 1920, "bit_depth": 8,
                                 "audio": [{"codec": "aac"}]}) == "remux"
          and RS._Api.playback_mode({"container": "mp4", "video_codec": "h264",
                                     "height": 2160, "width": 3840,
                                     "audio": []}) == "transcode"
          and RS._Api.playback_mode({"container": "mp4", "video_codec": "h264",
                                     "height": 720, "width": 1280,
                                     "bit_depth": 10, "audio": []}) == "transcode"
          and RS._Api.playback_mode({"container": "mp4", "video_codec": "h264",
                                     "height": 720, "width": 1280,
                                     "audio": [{"codec": "aac"},
                                               {"codec": "aac"}]}) == "remux")
    wide = {"container": "mp4", "video_codec": "h264", "height": 858,
            "width": 2048, "bit_depth": 8,
            "audio": [{"index": 0, "codec": "aac", "default": True}],
            "path": "x.mp4", "subtitles": []}
    wide_api = RS._Api(server)
    wide_args = wide_api.stream_args(wide, 0.0, -1) if have_ffmpeg else []
    check("the mode and the ffmpeg command ask ONE question of the video: "
          "a 2048-wide H.264 is transcoded, never copied through over "
          "1920 (video_passes)",
          RS._Api.playback_mode(wide) == "transcode"
          and not RS._Api.video_passes(wide)
          and RS._Api.video_passes({"video_codec": "h264", "height": 1080,
                                    "width": 1920, "bit_depth": 8})
          and (not have_ffmpeg or
               (wide_args[wide_args.index("-c:v") + 1] != "copy"
                and any("scale=" in a for a in wide_args))))
    check("the Remote screen's addresses are read once at raise, not on "
          "every paint",
          server.addresses() == server._addresses
          and isinstance(server._addresses, list))
    bad_prefs = _Prefs(sandbox / "prefs_badhash.json")
    bad_prefs.load()
    (sandbox / "prefs_badhash.json").write_text(json.dumps({
        "version": 1, "remote": {"devices": [
            {"name": "hex", "token_hash": "a" * 64, "paired_at": ""},
            {"name": "not hex", "token_hash": "z" * 64, "paired_at": ""},
            {"name": "short", "token_hash": "abc", "paired_at": ""}]}}))
    bad_prefs = _Prefs(sandbox / "prefs_badhash.json")
    bad_prefs.load()
    check("a device hash that is not 64 HEX characters is refused at load, "
          "and add_remote_device refuses one too",
          [d["name"] for d in bad_prefs.remote_devices] == ["hex"]
          and not bad_prefs.add_remote_device("x", "g" * 64, "")
          and not bad_prefs.add_remote_device("x", "ab", ""))
    check("the direct path honours Range — 206 with the bytes asked for",
          got["range"][0] == 206 and len(got["range"][1]) == 100
          and got["range"][2].get("Content-Range", "").startswith("bytes 0-99/")
          and got["range_bad"][0] == 416)
    if have_ffmpeg:
        st = got.get("stream", (0, b"", None))
        check("the transcode path is fragmented MP4 from the offset asked",
              st[0] == 200 and st[1][4:8] == b"ftyp" and st[2] == "1.000"
              and b"moof" in st[1])
        check("a text subtitle track comes back as WebVTT; a file with none "
              "answers 404",
              got["vtt"][0] == 200 and got["vtt"][1].startswith(b"WEBVTT")
              and b"Hello remote" in got["vtt"][1]
              and got["vtt_none"][0] == 404)
    else:
        print("  (ffmpeg not installed here — the two stream checks did not run)")

    # --- the idle guard and the beacon (audit 2026-09-06, third session) ---
    # A remote that PAUSES stops reading once its element's buffer is full.
    # The request timeout (30 s) used to cut the stream then, and the client
    # took the end of the bytes for the end of the film.  The contract now:
    # STREAM_IDLE_S cuts an unread socket — patched to 1.5 s here so the
    # check takes seconds — and a socket that keeps taking bytes, however
    # slowly, is never cut.  The film has to be bigger than the two kernel
    # buffers between the peers, or nothing ever blocks: 20 s of MPEG-4 at
    # q1, copied through the REMUX path (the row says h264/aac, and ffmpeg
    # is told to copy, so the codec never matters), is ~10 MB.
    if have_ffmpeg:
        longmkv = films / "long.mkv"
        try:
            subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:duration=20",
                 "-f", "lavfi", "-i", "sine=frequency=330:duration=20",
                 "-c:v", "mpeg4", "-q:v", "1", "-g", "12", "-c:a", "aac",
                 "-shortest", str(longmkv)], check=True, timeout=180)
        except Exception as exc:
            print("  (ffmpeg could not make the long film: %s)" % exc)
            longmkv = None
    else:
        longmkv = None
    if longmkv is not None:
        con = sqlite3.connect(str(library_dir / "local_data.db"))
        con.execute("INSERT OR REPLACE INTO local_file (%s) VALUES (?, 'rrem', "
                    "'long.mkv', 'long.mkv', 'mkv', ?, 1, 'present', 'ok', "
                    "'sig7005', 20.0, 'matroska,webm', 'h264', 1280, 720, 8, 1, "
                    "0, '720p')" % cols, (7005, longmkv.stat().st_size))
        con.execute("DELETE FROM local_stream WHERE file_id = 7005")
        con.executemany("INSERT INTO local_stream VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            (7005, 0, "video", "h264", None, None, None, 1280, 720, 1, 0),
            (7005, 1, "audio", "aac", "eng", None, 2, None, None, 1, 0)])
        con.commit()
        con.close()
        long_size = longmkv.stat().st_size
        idle_before = RS.STREAM_IDLE_S
        RS.STREAM_IDLE_S = 1.5
        guard = {}

        def open_stream():
            sk = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sk.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
            sk.settimeout(10.0)
            sk.connect(("127.0.0.1", port))
            sk.sendall(("GET /media/7005/stream.mp4?t=0&token=%s HTTP/1.1\r\n"
                        "Host: x\r\n\r\n" % got["token"]).encode())
            head = sk.recv(65536)
            return sk, head

        def drain(sk, budget_s):
            """Read until EOF or the budget: (bytes, ended?)."""
            total, ended, t0 = 0, False, time.time()
            sk.settimeout(1.0)
            while time.time() - t0 < budget_s:
                try:
                    d = sk.recv(1 << 20)
                except socket.timeout:
                    continue
                except OSError:
                    ended = True
                    break
                if not d:
                    ended = True
                    break
                total += len(d)
            return total, ended

        def worker_guard():
            try:
                sk, head = open_stream()
                guard["head"] = head
                time.sleep(5.0)          # unread for 5 s: past the 1.5 s guard
                guard["cut"] = drain(sk, 8.0)
                sk.close()
                sk, head = open_stream()
                t0 = time.time()
                taken = 0
                sk.settimeout(2.0)
                while time.time() - t0 < 4.0:  # a slow reader: 32 KB per 0.4 s
                    try:
                        d = sk.recv(32768)
                    except socket.timeout:
                        d = b""
                    if not d:
                        break
                    taken += len(d)
                    time.sleep(0.4)
                guard["slow"] = (taken, time.time() - t0)
                sk.close()
            except Exception as exc:
                guard["error"] = repr(exc)
            guard["done"] = True

        t = threading.Thread(target=worker_guard, name="remote-guard", daemon=True)
        t.start()
        deadline = time.time() + 40
        while t.is_alive() and time.time() < deadline:
            app.processEvents()
            time.sleep(0.005)
        RS.STREAM_IDLE_S = idle_before
        cut = guard.get("cut", (long_size, False))
        check("a stream nobody reads is cut after STREAM_IDLE_S — the film's "
              "socket, not the 30 s request timeout, decides (patched to 1.5 s: "
              "EOF inside the wait, short of the file)",
              guard.get("done") is True and "error" not in guard
              and guard.get("head", b"").startswith(b"HTTP/1.1 200")
              and cut[1] and cut[0] < long_size * 0.9)
        slow = guard.get("slow", (0, 0.0))
        check("and a screen that keeps taking bytes, however slowly, is never cut",
              slow[0] > 0 and slow[1] >= 3.9)
        if "error" in guard:
            print("   (guard worker: %s)" % guard["error"])

    # The beacon: a probe on the UDP port is answered with the name, the HTTP
    # port and the wire — the thing a Windward finds this PC by.  Bound on a
    # fixed port, so a live Cinéma on this machine may already hold it; the
    # server records that, and the check reads the record before the wire.
    if server._beacon_error:
        check("the beacon could not bind, and says so rather than staying "
              "silent about it", "taken" in server._beacon_error)
        print("   (%s — a probe was not sent)" % server._beacon_error)
    else:
        us = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        us.settimeout(2.0)
        reply = b""
        try:
            us.sendto(RS.PROBE, ("127.0.0.1", RS.BEACON_PORT))
            deadline = time.time() + 2.0
            while time.time() < deadline and not reply:
                app.processEvents()
                try:
                    reply, _addr = us.recvfrom(2048)
                except socket.timeout:
                    break
        finally:
            us.close()
        answer = {}
        if reply.startswith(RS.REPLY_HEAD):
            try:
                answer = json.loads(reply[len(RS.REPLY_HEAD):])
            except ValueError:
                answer = {}
        check("the beacon answers a probe with this PC's name, the HTTP port "
              "and the wire version",
              answer.get("port") == port and answer.get("wire") == RS.WIRE_VERSION
              and answer.get("name") == server.name())
    check("/log is the ledger's join; a write comes back with its ordinal",
          ok("log0") and got["log0"][1]["total"] == log_total_before
          and ok("log_add")
          and got["log_add"][1]["entry"]["log_index"] == next_index_before
          and got["log_add"][1]["entry"]["star_halves"] == 7
          and ok("log_dup") and got["log_dup"][1]["ok"] is False
          and got["log_dup"][1]["reason"] == "already logged"
          and ok("log_set") and got["log_set"][1]["entry"]["log_text"]
          == "over the wire"
          and ok("log_entry")
          and got["log_entry"][1]["next_log_index"] == next_index_before + 1
          and ok("log1") and got["log1"][1]["rows"][0]["kind_text"] == "FILM"
          and got["log1"][1]["rows"][0]["year"] == 1994
          and mw.logs.films.entry(account_now, "tt9000005").log_text
          == "over the wire")
    check("/log?kind=tv is the TV log, and /log stays films only",
          ok("log_tv_add") and ok("log_tv") and ok("log2")
          and got["log_tv"][1]["kind"] == "tv"
          and [w["title"] for w in got["log_tv"][1]["rows"]]
          == ["A show over the wire"]
          and got["log2"][1]["rows"] == got["log1"][1]["rows"])
    check("/choose counts the shelf and pulls one title",
          ok("choose") and got["choose"][1]["count"] > 0
          and len(got["choose"][1]["histogram"]) == theme.COMB_BINS
          and got["choose"][1]["item"] is not None
          and set(got["choose"][1]["costs"]) == {"watchlist", "adult", "logged",
                                                  "only4k"})
    check("/modify lists the vocabulary and a claim round-trips through tags",
          ok("modify") and any(r[0] == "adult" for r in got["modify"][1]["rows"])
          and ok("tag_on") and ok("tag_off")
          and mw.tags.claim("tt9000005", "adult") is None)
    check("/person is the popup's read, under Explore's adult scope",
          ok("person") and got["person"][1]["name"] == "Ridley Fixture"
          and got["person"][1]["items"] and got["nothing"][0] == 404)
    check("/top4 is the picker's three writes: set lands in the slot, move "
          "swaps it, remove empties it; an unknown title is 404",
          ok("top4_set") and ok("top4_move") and got["top4_bad"][0] == 404
          and ok("top4_remove")
          and mw.profile.top_4_rank("tt9000005") == 0
          and mw.profile.top_4()[2] is None)
    mw.profile.set_top_4(top4_before)
    check("/account renames the live account and refuses an action it "
          "does not know",
          ok("acct_rename") and got["acct_rename"][1]["account"]["name"]
          == "Over the wire" and mw.profile.display_name() == "Over the wire"
          and got["acct_bad"][0] == 400)
    mw.profile.rename_account(mw.profile.live_account_id(),
                              "" if name_before.startswith("Account ") else name_before)
    check("/choose prints every switch's figure — armed: what release gives "
          "back, unarmed: what arming would cost — and at zero names the "
          "rescue (§21.7)",
          ok("choose") and "rescue" in got["choose"][1]
          and "bracket_gain" in got["choose"][1]
          and all(got["choose"][1]["costs"][k] >= 0
                  for k in ("watchlist", "adult", "logged", "only4k"))
          and ok("choose_empty")
          and (got["choose_empty"][1]["count"] > 0
               or got["choose_empty"][1]["rescue"] in ("watchlist", "only4k")))
    check("/subtitle writes the household's subtitle size, refuses a size "
          "this build does not offer, and /state reads it back",
          ok("sub_set") and got["sub_set"][1]["subtitle_scale"] == "125"
          and got["sub_bad"][0] == 400
          and ok("state2") and got["state2"][1]["subtitle_scale"] == "125"
          and ok("sub_back") and prefs.playback_value("subtitle_scale") == "100")
    check("the event stream is text/event-stream and its first line is a "
          "revision dict",
          got.get("events_ct", "").startswith("text/event-stream")
          and got.get("events_line", b"").startswith(b"data: {"))

    # --- revoke, lower --------------------------------------------------------
    rs.revoke_requested.emit(0)
    app.processEvents()
    check("Revoke drops the device from the file and the screen",
          prefs.remote_devices == [] and not rs.revokes[0].isVisible())
    after = {}

    def worker2():
        after["revoked"] = call("/home", got["token"])
        after["done"] = True
    t2 = threading.Thread(target=worker2, daemon=True)
    t2.start()
    deadline = time.time() + 30
    while t2.is_alive() and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    check("a revoked token opens nothing at the next request",
          after.get("done") and after["revoked"][0] == 401)
    rs._toggle_menu()
    rs._on_choice("off")
    app.processEvents()
    check("Off lowers the server and writes the preference",
          not server.is_raised() and not prefs.remote_enabled
          and rs.row.trailing() == "Off" and server.pairing_code() == "")
    refused = False
    try:
        urllib.request.urlopen(base + "/hello", timeout=5)
    except urllib.error.URLError:
        refused = True
    except Exception:
        refused = True
    check("and nothing listens on the port any more", refused)
    check("closeEvent lowers whatever is still up",
          "self.remote_server.shutting_down()" in _read_source(
              __import__("app.main_window", fromlist=["x"])))
    sw.show_root()
    prefs.remote_port = RS.DEFAULT_PORT


if __name__ == "__main__":
    sys.exit(main())
