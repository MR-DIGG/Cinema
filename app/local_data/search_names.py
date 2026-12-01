"""The normalised names both search bars match against -- LAYOUT.md 9.9.

**The problem this exists to fix.**  Search used to be one case-insensitive
substring ``LIKE`` against ``matched_title.title_text``.  The stored string is
``Dr. No``; a person types ``dr no``; ``'dr no'`` is not a substring of
``'dr. no'``, so the panel showed nothing and looked broken.

**Measured, and it is not one film.**  Normalise every owned title and ask
whether the result is still a substring of the title as it is printed -- that
is, whether typing the film's own name the way a person types it would have
found it.  **1,137 of 4,447 owned titles fail that test**, a quarter of the
library.  Counted INSIDE that 1,137 rather than over the whole library, which
is a distinction the first draft of this paragraph got wrong: 629 carry a
colon, 185 an apostrophe, 167 a word the roman fold rewrites, 90 a full stop
after a letter, 76 an ampersand, 19 a combining accent.  The 1,137 is the
number that matters; the breakdown is only where it comes from, and the
categories overlap.

**Why the fix is a stored table and not a cleverer query.**  The comparison has
to happen against text that has already had the punctuation taken out of it, and
the function that does that -- ``match.parse.normalise`` -- is Python.  Calling
it per row per keystroke is 4,447 callbacks into the interpreter and cannot be
indexed.  So the normalising is done once, here, and the search bar compares two
strings that were normalised by the same function.  That function is
deliberately the *same* one Match uses to compare a filename to the catalogue,
not a second one that looks like it: the day the two diverge, search silently
stops finding what Match happily matched.

**Additive, so nobody re-runs Match.**  ``ensure`` opens the published
``matched_data.db`` read-write and runs ``CREATE TABLE IF NOT EXISTS``, which is
exactly what ``app/match_decisions.py`` already does and for the same reason: a
person cannot be asked to rebuild their library before they are allowed to
search it.  ``match.write`` fills the same table during a build, so after the
next Match this module finds its work already done and returns immediately.

**Rebuilt, never migrated.**  The table is derived from data that is all still
present, so a stale one is dropped and refilled rather than patched.  The stamp
in ``matched_meta`` carries ``NORMALISE_VERSION``, so editing ``normalise`` --
which the project has done once already -- invalidates every name in here
automatically.  A stamp that recorded only "built" would leave the library
matching against the old rules for ever, and nothing on screen would say so.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from . import schema
from .match.index import AKA_REGIONS
from .match.parse import (NORMALISE_VERSION, _ROMAN as ROMAN,
                          normalise, normalise_words)

#: Where a name came from.  Read back by ``library.suggest_titles`` as a
#: tiebreak -- an alias can never outrank a primary title, because some akas are
#: junk working titles (IMDb lists *Waif* for ``The Kid``) and a search that
#: answered ``waif`` with ``The Kid`` above an exact hit would look broken in the
#: other direction.
SOURCE_PRIMARY = "primary"
SOURCE_ORIGINAL = "original"
SOURCE_AKA = "aka"

#: Sort order for the above, spliced into the query as a CASE.  Kept here rather
#: than in ``library.py`` so the vocabulary and its ranking cannot drift apart.
SOURCE_ORDER = (SOURCE_PRIMARY, SOURCE_ORIGINAL, SOURCE_AKA)

#: Bumped when the rules in THIS file change -- the initial-collapsing below,
#: or which sources are indexed.  Separate from ``NORMALISE_VERSION``, which
#: belongs to Match and must not be bumped for a reason Match does not share:
#: doing so would invalidate ``match_index.db``, a gigabyte that takes minutes
#: to rebuild, because a search bar learned a new trick.
SEARCH_NAMES_VERSION = 4


def join_initials(words: list) -> list:
    """``['e', 't', 'the']`` -> ``['et', 'the']``.  The word-list half of
    ``collapse_initials``, split out so ``search_keys`` can apply it before
    deciding whether to fold roman numerals."""
    out, run = [], []

    def flush():
        if len(run) > 1:
            out.append("".join(run))
        else:
            out.extend(run)
        run.clear()

    for word in words:
        if len(word) == 1 and word.isalpha():
            run.append(word)
        else:
            flush()
            out.append(word)
    flush()
    return out


def fold_roman(words: list) -> list:
    """``['rocky', 'ii']`` -> ``['rocky', '2']``.  ``normalise``'s last step,
    named so ``search_keys`` can choose to skip it."""
    return [str(ROMAN[w]) if w in ROMAN else w for w in words]


def search_keys(raw: str) -> set:
    """Every spelling of one name that search should answer to.

    **Eight candidates, three independent choices, and every one of them is
    here because leaving it out broke a query somebody would really type:**

    * **the article kept or dropped** -- ``normalise`` drops a leading
      ``the``/``a``/``an``, which is right for Match and wrong for a person
      typing from the front.  Without the kept form, ``the c`` normalised to
      ``c``, fell under ``SUGGEST_MIN_CHARS`` and blanked the panel three
      keystrokes into *The Cameraman*.
    * **roman numerals folded or left alone** -- ``normalise`` folds a word
      that IS a roman numeral to its digit, which is how *Rocky II* and
      *Rocky 2* meet.  But a person typing *Godzilla vs. Hedorah* passes
      through ``Godzilla v``, and folding THAT gives ``godzilla 5``: measured
      before the fix, that query returned **nothing** where the substring bar
      it replaced returned eleven films, and ``The V`` answered with *The 5th
      Wave*.
    * **initials joined or not** -- ``E.T.`` is stored as two words.

    The alternative was to transform the query less, and it does not work:
    every one of these is a spelling the *stored name* can legitimately have,
    so the fix has to be more names, not a cleverer query.  ``suggest_titles``
    accordingly does the LEAST it can to what you type -- no article strip, no
    roman fold -- and this set is what meets it.

    Deduplicated, so the common title with no article, no numeral and no
    initials contributes exactly one row.
    """
    keys = set()
    for strip in (True, False):
        words = normalise_words(raw or "", strip_article=strip)
        if not words:
            continue
        for candidate in (words, join_initials(words)):
            keys.add(" ".join(candidate))
            keys.add(" ".join(fold_roman(candidate)))
    keys.discard("")
    return keys


def collapse_initials(text: str, strip_article: bool = True) -> str:
    """``E.T. the Extra-Terrestrial`` -> ``et the extra terrestrial``.

    **The one place normalising alone gives the wrong answer.**  ``normalise``
    turns every full stop into a space, so ``E.T. the Extra-Terrestrial`` is
    stored as ``e t the extra terrestrial`` -- and a person types ``et``, which
    is one word and matches none of it.  ``D.A.R.Y.L.`` is stored as five.
    17 owned titles carry a full stop between two word characters, and 100
    carry one after a letter -- but the count that matters is the module
    docstring's 1,137, not either of these.

    Only runs of **two or more** single letters are joined, which is what keeps
    ``Dr. Strangelove or: How I Learned`` intact: a lone ``I`` is a word
    somebody wrote, not an initial.  Digits are left alone for the same reason
    -- ``9 1 2 Weeks`` is a number that was spaced, not an acronym.

    **It takes a raw title and not a normalised key**, because by the time
    ``normalise`` has run some of the letters are gone.  ``_ROMAN`` holds three
    single letters -- **i, v and x** -- so ``F.I.X.`` normalises to ``f 1 10``
    and collapsing that would join digits.  (An earlier draft of this paragraph
    said L, C, D and M go the same way and that ``D.A.R.Y.L.`` becomes
    ``500 a r y 50``.  It does not: ``_ROMAN`` is keyed on the numerals IMDb
    sequel titles actually use, ``i``..``xx``, so ``D.A.R.Y.L.`` normalises to
    ``d a r y l``.  Three letters is still three too many.)  ``normalise_words``
    is the same pipeline stopped one step earlier, which is why this is the one
    caller that uses it.

    Returns the same string ``normalise`` would when there is nothing to join,
    so the caller can test identity and skip the write.
    """
    out, run = [], []

    def flush():
        if len(run) > 1:
            out.append("".join(run))
        else:
            out.extend(run)
        run.clear()

    return " ".join(fold_roman(join_initials(
        normalise_words(text, strip_article=strip_article))))


#: ``matched_meta`` keys.  Two, not one: the version says whether the names were
#: made by the current rules, and the source list says whether the catalogue was
#: readable at the time.  A library indexed without akas has to rebuild when the
#: catalogue appears, and one key could not tell that from "already current".
META_VERSION = "search_names_normalise_version"
META_SOURCES = "search_names_sources"


def _version() -> str:
    """Both halves, because either one changing invalidates every row here."""
    return "%s.%s" % (NORMALISE_VERSION, SEARCH_NAMES_VERSION)


def _meta(con: sqlite3.Connection, key: str) -> str:
    try:
        row = con.execute(
            "SELECT meta_value FROM matched_meta WHERE meta_key = ?",
            (key,)).fetchone()
    except sqlite3.Error:
        return ""
    return str(row[0]) if row and row[0] is not None else ""


def expected_sources(online_db: Path | None) -> str:
    """What a *complete* index would be built from, given this catalogue."""
    have_akas = bool(online_db) and Path(online_db).exists()
    names = [SOURCE_PRIMARY, SOURCE_ORIGINAL]
    if have_akas:
        names.append(SOURCE_AKA)
    return ",".join(names)


def is_current(con: sqlite3.Connection, online_db: Path | None) -> bool:
    """Is the table there, stamped by these rules, and as complete as it can be?

    The catalogue is part of the question and not an afterthought.  A library
    indexed on a machine where ``online_data.db`` had been deleted holds primary
    and original names only; when the catalogue comes back, ``expected_sources``
    changes and this answers False, which is the whole mechanism by which the
    aliases ever arrive.
    """
    try:
        con.execute("SELECT 1 FROM matched_title_search_name LIMIT 1")
    except sqlite3.Error:
        return False
    return (_meta(con, META_VERSION) == _version()
            and _meta(con, META_SOURCES) == expected_sources(online_db))


def _aka_names(con: sqlite3.Connection, online_db: Path) -> dict:
    """``tconst`` -> set of normalised alternate names, or ``{}``.

    **The restriction is ``match.index``'s, imported rather than repeated.**
    US / GB / XWW plus anything flagged as the original title is the same three
    regions Match's own tier 2 indexes; a second, similar list here is how the
    two would come to disagree about what a title is called.

    Failure is not an error.  The catalogue is a rebuildable 18 GB file that a
    person may have moved, and the names it would have added are a bonus on top
    of an index that already works -- so an unreadable one returns nothing and
    the caller stamps the index as sourceless-of-akas rather than refusing to
    build.
    """
    names: dict = {}
    try:
        con.execute("ATTACH DATABASE ? AS cat",
                    (Path(online_db).as_uri() + "?mode=ro",))
    except sqlite3.Error:
        return names
    try:
        holes = ",".join("?" for _ in AKA_REGIONS)
        rows = con.execute(
            "SELECT a.tconst, a.title"
            "  FROM cat.title_akas a"
            "  JOIN matched_title t ON t.tconst = a.tconst"
            " WHERE a.region IN (%s) OR a.is_original_title = 1" % holes,
            AKA_REGIONS)
        for tconst, title in rows:
            # Kept RAW.  ``add`` normalises, and ``collapse_initials`` needs the
            # stops that normalising removes -- an aka spelled ``E.T.`` has to
            # arrive spelled that way or its initialism is unrecoverable.
            if title:
                names.setdefault(tconst, set()).add(title)
    except sqlite3.Error:
        return {}
    finally:
        try:
            con.execute("DETACH DATABASE cat")
        except sqlite3.Error:
            pass
    return names


def build(con: sqlite3.Connection, online_db: Path | None = None) -> int:
    """Refill the table from the library in hand.  Returns rows written.

    One transaction, and the DELETE is inside it: a half-replaced index would
    answer some titles and not others, which is indistinguishable from a library
    that has lost half its films.
    """
    con.executescript(schema.MATCHED_SEARCH_SQL)
    con.executescript(schema.MATCHED_SEARCH_INDEX_SQL)

    akas = _aka_names(con, online_db) if online_db else {}
    rows = con.execute(
        "SELECT tconst, title_text, original_title_text FROM matched_title"
    ).fetchall()

    batch = []
    for tconst, title_text, original_text in rows:
        # Ordered, and the order is the point: a name reached by two routes is
        # written once under the STRONGER source, because the primary key is
        # (tconst, search_name) and the first write wins.  Most titles have
        # `original_title_text` equal to `title_text`, and every one of them
        # would otherwise be filed as an alias.
        seen = set()

        def add(raw, source):
            # Every spelling of this name, all filed under the SOURCE OF THE
            # NAME THEY CAME FROM rather than as extra sources -- `et the extra
            # terrestrial`, `the cameraman` and `godzilla vs hedorah` are not
            # different names for their films, they are the same name typed by
            # someone whose keyboard does not put full stops inside words, or
            # who starts at the front, or who is only halfway through a word.
            # See `search_keys` for why there are eight of them.
            #
            # Sorted, so the rows a build writes do not depend on set order --
            # the table is compared between builds and a stable order makes a
            # real difference readable.
            for candidate in sorted(search_keys(raw)):
                if candidate not in seen:
                    seen.add(candidate)
                    batch.append((tconst, candidate, source))

        for source, value in ((SOURCE_PRIMARY, title_text),
                              (SOURCE_ORIGINAL, original_text)):
            add(value, source)
        for raw in sorted(akas.get(tconst, ())):
            add(raw, SOURCE_AKA)

    con.execute("BEGIN")
    try:
        con.execute("DELETE FROM matched_title_search_name")
        con.executemany(
            "INSERT OR IGNORE INTO matched_title_search_name"
            " (tconst, search_name, search_name_source) VALUES (?, ?, ?)",
            batch)
        for key, value in ((META_VERSION, _version()),
                           (META_SOURCES, expected_sources(
                               online_db if akas else None))):
            con.execute("INSERT OR REPLACE INTO matched_meta"
                        " (meta_key, meta_value) VALUES (?, ?)", (key, value))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return len(batch)


def ensure(matched_db, online_db=None) -> int:
    """Build the index if it is missing or stale.  Returns rows written, or 0.

    The boot step, and the only caller that opens the live library read-write
    outside ``match_decisions``.  Zero back means "nothing needed doing", which
    is the case on every launch after the first.

    **Every failure is swallowed into a 0 on purpose.**  This runs on the boot
    thread behind the splash.  Search degrades to the old substring behaviour
    when the table is absent (``library.suggest_titles`` checks), so the cost of
    failing here is a worse search -- and the cost of raising is the frozen
    splash ``loader.BootWorker.run`` spends a paragraph refusing to allow.
    """
    path = Path(matched_db)
    if not path.exists():
        return 0
    con = None
    try:
        con = sqlite3.connect(str(path), timeout=10)
        if is_current(con, online_db):
            return 0
        return build(con, online_db)
    except Exception:
        return 0
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass
