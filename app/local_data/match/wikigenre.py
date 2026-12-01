"""Wikidata P136 turned into a vocabulary Explore can put on a rail — §9.13.

Build-order item 28.  ``wd_genre`` has been downloaded since the catalogue
pipeline was written and has never been read by anything.  It reaches **3,990
of 4,298 owned titles** and carries the labels IMDb's twenty-four cannot say:
*slasher* 110, *neo-noir* 76, *heist* 70, *time-travel* 57, *kaiju* 56.  §9.13
gives it exactly one job — **rails, never filters** — and the whole reason it
can have that job is that this module cleans it first.

**Why this lives here and not in ``online_data/assemble.py``, which is where
§12 item 28 put it.**  Two reasons, and the second is the decisive one:

1.  ``online_data.db`` is eighteen gigabytes and is rebuilt only by a
    ``Fetch Catalogue`` that re-downloads IMDb.  A vocabulary that could only
    appear after that run would put rows 2 and 4 — the two rails the whole
    model turns on — hours behind a button nobody presses twice.  Match is
    already being re-run for item 20's ``matched_title_person``.
2.  **Half of the table cannot be computed in ``assemble.py`` at all.**  §12
    item 28 asks the vocabulary table to carry ``parent_genre``,
    ``containment_pct`` and ``title_count`` "so the child/theme split is
    computed once at Match time rather than per page" — and those three are
    facts about *what the user owns*, which the catalogue does not know.
    Splitting the label rules from the aggregate would put one rule in two
    files on two rebuild cadences, which is the drift §16.7 exists to stop.

What item 28 was actually protecting is untouched: **the read layer must not
be where a vocabulary is invented.**  ``library.py`` reads two finished tables
and applies no rule of its own.

Everything above ``fetch_owned`` is a pure function over strings, so the three
cleaning rules are testable with no database at all — which is how
``credits_rows`` was written for item 20, and for the same reason.
"""

from __future__ import annotations

import collections
import sqlite3
from pathlib import Path
from typing import Iterable

#: A label may name its own medium, and Wikidata is inconsistent about whether
#: it does.  ``drama film`` / ``drama``, ``comedy horror`` / ``comedy horror
#: film``, ``drama television series`` / ``drama`` are the same genre written
#: three ways, and on the live data **fifty-four** of the 158 labels with eight
#: or more owned titles carry one of these tails.
#:
#: **Longest first**, because ``" anime and manga"`` also ends in nothing this
#: list would reach if ``" anime"`` were tried before it.
MEDIUM_SUFFIXES = (
    " television series",
    " television program",
    " television film",
    " anime and manga",
    " fiction",
    " series",
    " movie",
    " anime",
    " film",
)

#: Rule 2 — **drop IMDb synonyms.**  A P136 label that restates the filter axis
#: is not a rail, it is the Filter menu written twice: ``drama film`` is 1,320
#: owned titles and ``Filter → Genre → Drama`` is 1,683 of them.  §9.13's three
#: vocabularies each do one job, and a label that can do IMDb's job belongs to
#: IMDb.
#:
#: Mapped rather than listed, so the table also records *which* IMDb genre each
#: spelling means.  Both vocabularies are published, so this is a translation
#: between two fixed lists and not a judgement that can rot.
IMDB_SYNONYM = {
    "action": "Action", "adventure": "Adventure",
    "animation": "Animation", "animated": "Animation",
    "biography": "Biography", "biographical": "Biography",
    "comedy": "Comedy", "crime": "Crime",
    "documentary": "Documentary", "drama": "Drama",
    "family": "Family", "fantasy": "Fantasy",
    "film noir": "Film-Noir", "noir": "Film-Noir",
    "game show": "Game-Show",
    "history": "History", "historical": "History",
    "horror": "Horror", "music": "Music", "musical": "Musical",
    "mystery": "Mystery", "news": "News",
    "reality television": "Reality-TV",
    "romance": "Romance", "romantic": "Romance",
    "science fiction": "Sci-Fi", "short": "Short",
    "sport": "Sport", "sports": "Sport",
    "talk show": "Talk-Show", "thriller": "Thriller",
    "war": "War", "western": "Western", "adult": "Adult",
}

#: Rule 3 — **drop production meta.**  These describe how a thing was made or
#: how it is told, not what it is, and a rail called *Independent film* is a
#: rail about financing.  All three were found by reading the live list rather
#: than reasoned: ``independent film`` 62, ``speculative fiction`` 80,
#: ``flashback film`` 53.
#:
#: Deliberately short.  ``silent film`` 12 is *not* here — an era is something
#: you can want to watch, and the test is whether the label answers "what shall
#: I put on", not whether it is about production.
PRODUCTION_META = frozenset({"independent", "speculative fiction", "flashback"})

#: Rule 4, and the only rule that adds rather than removes — §9.13's
#: "Christmas, counted properly".  ``christmas film`` is a real P136 label with
#: **226** owned titles; a substring match on the title finds **267**; the
#: overlap is only **87**, so the union is **406** and each method contributes
#: far more than it duplicates.  Verified against the live library 2026-08-25,
#: and the three numbers are exactly §9.13's.
#:
#: The label alone misses the whole made-for-television end, because nobody
#: edits Wikidata for *A Very Corgi Christmas*.  The substring alone misses the
#: whole classic end, because a film from 1946 does not put the word in its
#: title — *It's a Wonderful Life*, *The Apartment*, *Holiday Inn*.
#:
#: **This table has exactly one row and must be hard to add a second to.**
#: Every holiday word was searched across all 365 raw labels and Christmas is
#: the only one that is a datapoint; the honest version of Halloween is Horror
#: in October, which is a season applied to a filter and not a rail.  A word
#: only belongs here if it essentially never means something else in a title.
TITLE_UNION = {"christmas film": "christmas"}


def strip_medium(label: str) -> str:
    """``"drama television series"`` → ``"drama"``.  One suffix, longest first."""
    for suffix in MEDIUM_SUFFIXES:
        if label.endswith(suffix) and len(label) > len(suffix):
            return label[:-len(suffix)]
    return label


def canonical(label: str, known: frozenset | set) -> str:
    """Rule 1 — **merge alias pairs**, and only where the pair is real.

    ``romantic comedy`` 144 and ``romantic comedy film`` 125 are one label;
    ``comedy horror`` 101 and ``comedy horror film`` 36 are one label.  §9.13
    asks for "a stored alias table, not a fuzzy match", and this is how the
    stored table gets built: strip the medium, and **keep the stripped form
    only if Wikidata itself uses it as a label elsewhere**.  Exact string
    equality against the vocabulary the catalogue actually holds — there is no
    similarity measure anywhere in it, and the answer is stored in
    ``matched_wikigenre`` once per Match rather than recomputed per page.

    The ``known`` guard is the whole of the correctness.  Without it
    ``children's film`` 182 would become ``children's``, which is not a genre,
    is not a label, and would print as a rail head reading *Children's*.  With
    it, that label is left exactly as Wikidata wrote it.
    """
    stripped = strip_medium(label)
    return stripped if stripped != label and stripped in known else label


def is_dropped(label: str) -> str:
    """``""`` to keep, or the rule that rejects it — ``synonym`` / ``meta``.

    A **string** and not a bool because both callers want to say which rule
    fired: the writer logs the two counts, and the test that this module is
    doing anything at all is that the two are non-zero.
    """
    base = strip_medium(label)
    if label in IMDB_SYNONYM or base in IMDB_SYNONYM:
        return "synonym"
    if label in PRODUCTION_META or base in PRODUCTION_META:
        return "meta"
    return ""


def parent_of(titles: Iterable[str], imdb_genres: dict) -> tuple:
    """``(parent_genre, containment_pct)`` — §9.13's child/theme number.

    The share of a label's owned titles that also carry its commonest IMDb
    genre.  ``sword and sorcery`` is 100% Adventure and ``slasher`` 97% Horror
    — children, and row 4 deals from them.  ``detective`` is 47% Crime and
    ``ghost film`` 49% Horror — themes, and row 2 deals from them, because a
    rail called *Detective · 49* pulls comedies, noirs and children's films
    into one strip and that is a cut no genre filter can make.

    Computed here, at Match time, and stored — **not per page**.  §9.13 is
    emphatic that the 70% split decides only what the *unfiltered* page shows;
    once a genre has been chosen the page scopes and intersects and this number
    is not consulted at all.
    """
    counts = collections.Counter()
    seen = 0
    for tconst in titles:
        seen += 1
        counts.update(imdb_genres.get(tconst) or ())
    if not seen or not counts:
        return "", 0.0
    genre, n = counts.most_common(1)[0]
    return genre, round(100.0 * n / seen, 1)


def fetch_owned(online_db: Path, tconsts: Iterable[str],
                titles_by_tconst: dict | None = None) -> dict:
    """``{tconst: {label, …}}`` for every owned title, already cleaned.

    One pass over a temp table, exactly as ``write.fetch_titles`` does for
    country and language, and through ``wd_primary_item`` for the reason that
    table exists: ``wd_item.tconst`` is not unique, so joining ``wd_genre``
    through ``wd_item`` would fan ``tt2171359`` into nineteen copies of every
    label it carries and inflate every count in the vocabulary.

    ``titles_by_tconst`` is only for :data:`TITLE_UNION`; omit it and the
    substring half of the Christmas rule simply does not run.
    """
    ids = [t for t in tconsts if t]
    if not ids:
        return {}
    conn = sqlite3.connect(f"file:{online_db}?mode=ro", uri=True, timeout=30)
    try:
        # The alias rule asks whether a stripped label exists **anywhere in
        # Wikidata's vocabulary**, not just among the owned titles.  Scoping it
        # to what is owned would make the merge depend on the library: buy one
        # more film and ``comedy horror film`` would silently start folding
        # into ``comedy horror``, changing a rail's identity for a reason that
        # has nothing to do with it.  2,281 distinct labels on the live data.
        known = {str(row[0]).strip().lower()
                 for row in conn.execute(
                     "SELECT DISTINCT label FROM wd_genre "
                     "WHERE label IS NOT NULL AND label <> ''")}
    except sqlite3.Error:
        conn.close()
        return {}
    try:
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("CREATE TEMP TABLE want_wg (tconst TEXT PRIMARY KEY)")
        conn.executemany("INSERT OR IGNORE INTO want_wg (tconst) VALUES (?)",
                         [(i,) for i in ids])
        out: dict[str, set] = {}
        for tconst, label in conn.execute(
                "SELECT p.tconst, g.label"
                "  FROM wd_primary_item p"
                "  JOIN wd_genre g ON g.qid = p.qid"
                " WHERE p.tconst IN (SELECT tconst FROM want_wg)"):
            if not label:
                continue
            name = canonical(str(label).strip().lower(), known)
            if not name or is_dropped(name):
                continue
            out.setdefault(str(tconst), set()).add(name)
    except sqlite3.Error:
        return {}
    finally:
        conn.close()

    for label, needle in TITLE_UNION.items():
        # **Through ``canonical`` and ``is_dropped``, exactly like a P136 label
        # arriving from the query above.**  Inserting the raw key was a real
        # trap: if Wikidata ever carries a bare ``christmas`` label, the 226
        # tagged titles would be stored under ``christmas`` and the 267
        # title-matched ones under ``christmas film``, and the page could offer
        # two rails over overlapping sets — a union that quietly became a
        # split.  (Measured 2026-08-25: it does not carry one, so today the two
        # do collide correctly. That is a coincidence, and this is the rule.)
        name = canonical(label, known)
        if not name or is_dropped(name):
            continue
        for tconst, text in (titles_by_tconst or {}).items():
            if needle in str(text or "").lower():
                out.setdefault(str(tconst), set()).add(name)
    return out


def vocabulary(assignments: dict, imdb_genres: dict, floor: int = 6) -> list:
    """``[(wikigenre, parent_genre, containment_pct, title_count), …]``.

    ``floor`` is §9.13's six, and it is **geometry rather than quality**:
    ``RAIL_TRACK_W`` 1238 over ``TILE_PITCH`` 164 is about seven and a half
    tiles, so three tiles fill 40% of the track with both chevrons disabled and
    read as a rail that failed to load.  Applied here so the snapshot does not
    carry a hundred labels no rail can ever be made from — but **not** applied
    to the join table, which keeps every cleaned label, because a genre page
    intersects and a label with four owned titles overall may have six inside a
    genre.  The floor is a property of an *unrequested* rail; §9.11 already
    says a rail the user asked for has no floor at all.

    Measured on the live library 2026-08-25 **at this default floor of six**:
    **123 labels — 90 children and 33 themes — covering 2,934 titles.**  (At a
    floor of eight it is 115 / 83 / 32, which is the figure §9.13's design was
    written against; the shipped floor is six, and quoting the eight-figure for
    a six-floor function was a small lie this docstring used to tell.)
    """
    by_label: dict[str, set] = {}
    for tconst, labels in assignments.items():
        for label in labels:
            by_label.setdefault(label, set()).add(tconst)
    rows = []
    for label, titles in by_label.items():
        if len(titles) < floor:
            continue
        parent, pct = parent_of(titles, imdb_genres)
        rows.append((label, parent, pct, len(titles)))
    rows.sort(key=lambda r: (-r[3], r[0]))
    return rows
