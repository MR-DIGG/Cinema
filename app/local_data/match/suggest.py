"""Ten catalogue titles a parked file might be, ranked for a person to choose.

**This is not a second matcher, and the difference is the whole module.**
``resolve.py`` decides *without* a person and therefore refuses whenever the
evidence is thin -- that is what parks a file in the first place.  This module
runs after the refusal, in front of somebody who is looking at the file, and
its job is the opposite one: never refuse, always offer, and say how sure it
is.  Two consequences follow, and both would be defects in ``resolve.py``:

*The search is widened until something comes back.*  ``index.Lookup`` asks one
question -- the exact normalised title -- because a match made on a looser key
is a match nobody checked.  Sixty files in the live library have no candidate
at all under that key: *Millenium Actress* (a typo), *Highlander IV Endgame*
(the catalogue says *Highlander: Endgame*), *The Adventures of Tintin S03* (a
season folder read as part of the name).  Every one of them is findable by a
looser key, and every one of them is safe to find here, because the answer is
shown to somebody before it is written.

*Popularity counts at full strength.*  ``W_POPULARITY`` is capped at 0.05 in
the scorer for a stated reason: a machine that leans on a prior silently
attaches your file to the famous film of the same name.  Ranking ten rows for a
person is not that -- it is putting the likely one where they will look first,
with the vote count printed beside it -- so the prior here is worth several
factors of e.  **This is a deliberate divergence from §11.4.6, not an
oversight; it is safe only because nothing this module returns is ever written
without a press.**

**The figure the window shades by is a SHARE, not a score.**  Match scored
*Coco* (Pixar, 723,020 votes) 1.0988 and *Coco* (Neil Boultby, 52 votes) 1.0644
and refused both -- 0.034 apart.  Shade a row by that number and all ten rows
come out the same colour, which is precisely the information the window exists
to add.  ``share`` is a softmax over the ten shown, so it says *which of these
ten*, and it is named apart from ``match_score`` -- Match's own arithmetic,
carried on the same row -- because a reader who confuses the two will
misunderstand every screen that shows them.
"""

from __future__ import annotations

import difflib
import math
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from . import parse as match_parse
from . import resolve as match_resolve

# ------------------------------------------------------------- the arithmetic
# One table, argued with rather than tuned in place -- resolve.py's own
# convention.  The units are deliberately readable:
#
#   score term      one ACCEPT_MARGIN of match score = one factor of e
#   prior term      one decade of IMDb votes         = one factor of e
#   title term      a wholly different title costs 8 -- enough that no prior
#                   can carry a candidate whose name does not match
#
# Measured over the 273 parked files in the live library on 2026-08-25: the
# right answer ranked first in 9 of 13 hand-checked cases and inside the top
# three in 10.  The failures are honest and are why the search field exists:
# *Andrew Lloyd Webber's Love Never Dies* (the catalogue calls it *Love Never
# Dies*), *F9*, and *The Legend of Aang* (the catalogue calls it *Avatar*).

W_SCORE_UNIT = 0.10       # ACCEPT_MARGIN; the score's natural unit
W_SCORE_ORIGIN = 0.72     # ACCEPT_SCORE; where the score term crosses zero
W_PRIOR = 1.0             # per decade of votes
W_TITLE = 8.0             # per unit of (1 - similarity)
VOTE_FLOOR = 10           # so a title with no votes is one decade, not -inf

#: How many rows a pass may contribute.  A cap rather than a total, because
#: the ladder's cheap passes are its least precise ones and an uncapped
#: ``prefix`` pass on a common first word fills the shortlist with rubbish
#: before the precise pass below it has run.
PASS_CAP = 30

#: How many distinct titles are enough to stop reaching further.  Three times
#: the ten shown: the last pass is a full scan and buying a better tenth row
#: with 200 ms is a bad trade, while buying a better *first* row is not.
POOL_ENOUGH = 30

#: Words too common to search on their own.
_STOP = frozenset({"the", "a", "an", "of", "and", "to", "in", "on", "at",
                   "is", "it", "ii", "iii", "2", "3"})

_COLUMNS = ("tconst, norm_title, media_kind, year, runtime_min, imdb_votes, "
            "match_weight")


@dataclass
class Suggestion:
    """One catalogue title, ranked -- everything a row on screen needs.

    ``match_score`` and ``share`` are both on this object and they are
    different quantities.  ``match_score`` is what ``resolve.score_candidate``
    computed for this candidate against this file, on the same scale Match
    refused it at; ``share`` is this module's own posterior across the ten.
    """
    tconst: str
    title: str = ""
    year: int | None = None
    media_kind: str | None = None
    runtime_min: int | None = None
    votes: int = 0
    rating: float | None = None
    directors: str = ""
    match_score: float = 0.0
    share: float = 0.0
    similarity: float = 0.0
    found_by: str = ""                       # which pass reached it
    why: list[str] = field(default_factory=list)   # resolve's reason tokens


def similarity(guess_norm: str, candidate_norm: str) -> float:
    """Half a character measure, half a word measure -- and it needs both.

    Characters alone let *Peter Kay: Live at the Top of the Tower* outrank
    *Peter Pan* for ``peter pan ii return to neverland``: the letters line up
    for a while and nothing notices that not one whole word is shared.  Words
    alone throw away the typo case this module exists for -- ``millenium`` and
    ``millennium`` share no token at all.  Each measure covers the other's
    blind spot, so the mean of the two is the one that survived measurement.
    """
    if not guess_norm or not candidate_norm:
        return 0.0
    a, b = set(guess_norm.split()), set(candidate_norm.split())
    jaccard = len(a & b) / max(1, len(a | b))
    chars = difflib.SequenceMatcher(None, guess_norm, candidate_norm).ratio()
    return 0.5 * chars + 0.5 * jaccard


def _logit(match_score: float, votes: int | None, sim: float) -> float:
    prior = math.log10((votes or 0) + VOTE_FLOOR)
    return ((match_score - W_SCORE_ORIGIN) / W_SCORE_UNIT
            + W_PRIOR * (prior - 1.0)
            + W_TITLE * (sim - 1.0))


def shares(logits: list[float]) -> list[float]:
    """Softmax, shifted by the maximum so a long list cannot overflow."""
    if not logits:
        return []
    top = max(logits)
    weights = [math.exp(v - top) for v in logits]
    total = sum(weights) or 1.0
    return [w / total for w in weights]


def _prefix_bounds(prefix: str) -> tuple[str, str]:
    """``[prefix, prefix+1)`` -- an index range, never a ``LIKE``.

    ``LIKE 'x%'`` cannot use ``ix_mindex_norm`` unless the connection happens
    to have ``case_sensitive_like`` set, and norm_title is three million rows.
    A half-open range is the same question asked in a way the index answers.
    """
    return prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)


class Suggester:
    """Read side of the ladder, holding both files open for the window's life.

    Mirrors ``index.Lookup``: connections are opened once and closed by the
    caller, because a window that asks a question per selected row would
    otherwise pay the open twice per press.
    """

    def __init__(self, index_db: Path, online_db: Path) -> None:
        self._index = self._open(index_db)
        self._online = self._open(online_db)
        #: How many distinct titles the LAST call reached, before ``want`` cut
        #: it down.  A caller offering a *More* control needs to know whether
        #: asking again would return anything new, and comparing the returned
        #: length against ``want`` cannot tell it: a pool of exactly ten and a
        #: pool of sixty both answer ten.
        self.last_pool = 0

    @staticmethod
    def _open(path: Path) -> sqlite3.Connection | None:
        try:
            con = sqlite3.connect(f"file:{Path(path)}?mode=ro", uri=True,
                                  timeout=10)
        except sqlite3.Error:
            return None
        con.row_factory = sqlite3.Row
        return con

    @property
    def available(self) -> bool:
        """False when either file is missing -- a first run, or a deleted
        catalogue.  The window shows a sentence rather than an empty list."""
        return self._index is not None and self._online is not None

    def close(self) -> None:
        for con in (self._index, self._online):
            try:
                if con is not None:
                    con.close()
            except sqlite3.Error:
                pass
        self._index = self._online = None

    # ------------------------------------------------------------- the passes
    def _rows(self, sql: str, params: tuple) -> list[sqlite3.Row]:
        if self._index is None:
            return []
        try:
            return self._index.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []

    def _exact(self, norm: str) -> list[sqlite3.Row]:
        if not norm:
            return []
        return self._rows(
            f"SELECT {_COLUMNS} FROM mindex_entry WHERE norm_title = ?",
            (norm,))

    def _prefix(self, prefix: str, limit: int = PASS_CAP) -> list[sqlite3.Row]:
        if len(prefix) < 4:
            return []
        low, high = _prefix_bounds(prefix)
        return self._rows(
            f"SELECT {_COLUMNS} FROM mindex_entry "
            "WHERE norm_title >= ? AND norm_title < ? "
            "ORDER BY imdb_votes DESC LIMIT ?", (low, high, limit))

    def _contains(self, token: str, limit: int = PASS_CAP) -> list[sqlite3.Row]:
        return self._rows(
            f"SELECT {_COLUMNS} FROM mindex_entry WHERE norm_title LIKE ? "
            "ORDER BY imdb_votes DESC LIMIT ?", (f"%{token}%", limit))

    def _pool(self, guess: match_parse.Guess,
              extra_norms: tuple[str, ...] = ()) -> dict:
        """Every candidate any pass reached, with the pass that reached it.

        **Every pass runs; none of them stops the ladder.**  The first version
        stopped as soon as ten were in hand, and a first-word prefix pass on
        ``millenium actress`` filled all ten with *Millenium Piss 1* and
        friends before the character-stem pass that finds *Millennium Actress*
        had run.  Passes are ordered by precision so that the *found_by* label
        on a row is the tightest key that reached it, and ranking decides the
        rest.
        """
        norm = guess.norm_title
        pool: dict[str, tuple[sqlite3.Row, str]] = {}

        def add(rows, label, cap=PASS_CAP):
            for row in (rows if cap is None else rows[:cap]):
                pool.setdefault(str(row["tconst"]), (row, label))

        # The two exact passes are uncapped: an exact normalised title is the
        # only key in this file that Match itself would have trusted, so
        # dropping one of its answers to a cap would hide the right row.
        add(self._exact(norm), "exact", cap=None)
        for other in extra_norms:
            if other and other != norm:
                add(self._exact(other), "reading", cap=None)

        words = norm.split()
        for count in range(len(words) - 1, 0, -1):
            add(self._prefix(" ".join(words[:count])), "prefix")
        for cut in (8, 6):
            if len(norm) > cut:
                add(self._prefix(norm[:cut]), "stem")

        if len(pool) < POOL_ENOUGH:
            tokens = sorted((w for w in words if len(w) >= 5 and w not in _STOP),
                            key=len, reverse=True)
            for token in tokens[:2]:
                add(self._contains(token), "contains")
        return pool

    # ----------------------------------------------------------- the ranking
    def _rank(self, guess: match_parse.Guess, duration_s: float | None,
              extra_norms: tuple[str, ...], want: int) -> list[Suggestion]:
        pool = self._pool(guess, extra_norms)
        self.last_pool = len(pool)
        if not pool:
            return []
        scored: list[tuple[float, Suggestion]] = []
        for tconst, (row, label) in pool.items():
            card = match_resolve.score_candidate(guess, row, duration_s)
            sim = similarity(guess.norm_title, str(row["norm_title"] or ""))
            votes = int(row["imdb_votes"] or 0)
            scored.append((
                _logit(card.score, votes, sim),
                Suggestion(tconst=tconst, year=row["year"],
                           media_kind=row["media_kind"],
                           runtime_min=row["runtime_min"], votes=votes,
                           match_score=card.score, similarity=round(sim, 3),
                           found_by=label, why=list(card.reasons)),
            ))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        keep = scored[:want]
        out = [suggestion for _, suggestion in keep]
        # The share is over the rows SHOWN, not over the pool: it answers
        # "which of these", which is the only question the window asks.  Ten is
        # the usual number and *More* can raise it; the denominator follows
        # what is on screen, because that is what the shading is comparing.
        for suggestion, weight in zip(out, shares([logit for logit, _ in keep])):
            suggestion.share = weight
        self._hydrate(out)
        return out

    def _hydrate(self, rows: list[Suggestion]) -> None:
        """Fill in what only the catalogue knows: the title itself.

        ``mindex_entry`` stores the *normalised* title, and so does
        ``candidates_json`` -- neither can print a row.  This is why the window
        cannot be built out of the stored shortlist alone, and why re-running
        the search costs almost nothing by comparison: the catalogue has to be
        opened either way.
        """
        if not rows or self._online is None:
            return
        ids = [r.tconst for r in rows]
        marks = ",".join("?" * len(ids))
        by_id = {r.tconst: r for r in rows}
        try:
            for row in self._online.execute(
                    "SELECT id, title, year, kind, runtime, votes, rating "
                    f"FROM media WHERE id IN ({marks})", ids):
                item = by_id.get(str(row["id"]))
                if item is None:
                    continue
                item.title = str(row["title"] or "")
                # The catalogue's own columns win over the index's copies:
                # the index was built from an older catalogue whenever
                # ``is_current`` let it survive a rebuild.
                item.year = row["year"]
                item.media_kind = row["kind"]
                item.runtime_min = row["runtime"]
                item.votes = int(row["votes"] or 0)
                item.rating = row["rating"]
        except sqlite3.Error:
            return
        try:
            crew = {}
            for row in self._online.execute(
                    f"SELECT tconst, directors FROM title_crew "
                    f"WHERE tconst IN ({marks})", ids):
                if row["directors"]:
                    crew[str(row["tconst"])] = [
                        n for n in str(row["directors"]).split(",") if n][:2]
            wanted = sorted({n for names in crew.values() for n in names})
            names = {}
            if wanted:
                marks_n = ",".join("?" * len(wanted))
                names = {str(r["nconst"]): str(r["primary_name"] or "")
                         for r in self._online.execute(
                             "SELECT nconst, primary_name FROM name "
                             f"WHERE nconst IN ({marks_n})", wanted)}
            for tconst, ids_ in crew.items():
                item = by_id.get(tconst)
                if item is not None:
                    item.directors = ", ".join(
                        names[n] for n in ids_ if names.get(n))
        except sqlite3.Error:
            # A director line is a nicety; a missing one must not cost the row.
            return

    # -------------------------------------------------------------- the doors
    def for_file(self, rel_path: str, duration_s: float | None = None,
                 want: int = 10) -> list[Suggestion]:
        """The ten for one file, read the way Match read it."""
        readings = match_parse.readings(rel_path)
        if not readings:
            return []
        extra = tuple(r.norm_title for r in readings[1:])
        return self._rank(readings[0], duration_s, extra, want)

    def for_folder(self, folder_name: str, kind: str | None = None,
                   want: int = 10) -> list[Suggestion]:
        """The ten for a whole folder, from the folder's own name.

        **No duration is passed, and that is the decision.**  A folder has no
        one duration -- ``Grimm · 2011 - Extras`` holds clips of three minutes
        beside episodes of forty-five -- and §11.4.6 already says in as many
        words that a series' ``runtime_min`` is not an episode's duration and
        must not be scored against one.  Taking a median here would have been
        the same mistake wearing a statistic.
        """
        return self._rank(match_parse.guess_from_name(folder_name, kind=kind),
                          None, (), want)

    def for_tconst(self, tconst: str) -> "Suggestion | None":
        """One named title, with no ladder and no ranking -- or ``None``.

        **The door a decision already made comes back through.**  Every other
        door here starts from a string and asks the catalogue what it might
        be; this one starts from an answer.  Window 8's decided list has to
        print the title a person chose and show it marked among the
        suggestions, and neither is reachable by searching: the whole reason a
        pin exists is that the ladder did not reach that title from this
        file's name.

        ``share`` and ``match_score`` stay zero, and that is honest rather
        than lazy -- both are quantities *about a comparison*, and there is no
        comparison here.  A row drawn from this must not be shaded as though
        it had won one.

        ``None`` means the catalogue does not hold the id at all: a pin
        written against a title a later catalogue dropped, which would
        otherwise be an unexplained blank row.
        """
        wanted = str(tconst or "").strip()
        if not wanted or self._online is None:
            return None
        found = Suggestion(tconst=wanted, found_by="decided")
        self._hydrate([found])
        return found if found.title else None

    def for_query(self, text: str, kind: str | None = None,
                  year: int | None = None, duration_s: float | None = None,
                  want: int = 10) -> list[Suggestion]:
        """The ten for a title somebody typed.

        The same ladder on a different string.  Three of the parked files in
        the live library are titles no key derived from the filename can reach
        -- the catalogue simply calls them something else -- so this is not a
        convenience, it is the only way those files ever get placed.
        """
        cleaned = str(text or "").strip()
        if not cleaned:
            return []
        # A typed title is read with the same reader as a folder name, so
        # "Alien 3 (1992)" gives up its year here exactly as it would on disk.
        guess = match_parse.guess_from_name(cleaned, kind=kind)
        if year is not None:
            guess.year = year
        return self._rank(guess, duration_s, (), want)
