"""Which nine rails Explore shows this week — ``LAYOUT.md`` §9.13, item 29.

**This module adds no widget.**  It builds ``RailSpec``s, and every one of them
goes through the ``TileRow`` that already exists.  That is the whole reason the
row model was affordable: ``RailSpec``'s own docstring promised that adding a
rail should be one value rather than a new code path, and this is the promise
being collected — eight ``rail_kind`` values, one ``Library`` query behind each
(``library.RAIL_KINDS``), and nothing at all in ``tiles.py``.

    1  Recently added      recent       fixed
    2  A theme             wikigenre    weekly, from the labels UNDER 70%
    3  A director          director     weekly, movies only
    4  A subgenre          wikigenre    weekly, from the labels AT OR OVER 70%
    5  A decade            decade       weekly
    6  Not in English      foreign      fixed
    7  The famous ones     famous       fixed
    8  An anniversary      anniversary  weekly
    9  Your highest rated  rated_by_you fixed, from `user_log.db`'s own stars

Three rules carry it, and each replaces something that was tried and failed:

* **A rail the page offers unprompted must hold at least six titles**
  (``library.RAIL_FLOOR``), and a rail the user *asked for* has no floor at
  all.  Six is geometry, not quality — see the constant.
* **Define a rail by a rank, never by a threshold.**  "Votes ≥ 400,000" is 495
  titles on this library, twelve times the cap, so the rail would silently vanish
  and its whole kind would go missing from the page.  "The forty most-voted" is
  forty titles on any library, on any day.
* **Rank the deck before shuffling it, and that is what stops the page feeling
  arbitrary.**  Ordering candidates by the quality of the *set* — the mean
  rating and mean votes of the owned titles in it — is the difference between
  being offered Villeneuve and being offered a director with eight
  direct-to-video credits.  A count floor cannot do this job: at a floor of
  eight the second one qualifies and the first does not.

  **The deck is the top half of the ranked pool** (:data:`DECK_TOP`), and §9.13
  is in tension with itself about that: it says both "dealing only from the top
  of the ranked deck" and "guaranteed to have shown you all 127 directors
  before it shows you any of them twice".  Both cannot hold — dealing from the
  top means never dealing the rest.  The first is the one with a reason behind
  it, so the deck **is** the good half and "all of them" means all of the deck.
  This was found by review: for a while ``top`` was accepted and never passed,
  which made ``rank_pool`` decorative and every candidate equally likely.

**Rotation is a shuffled deck, not a dice roll.**  Shuffle each pool once, deal
one per week, reshuffle when the deck is exhausted — random-feeling, never
repeating, and guaranteed to have shown you the whole deck before showing you
any of it twice.  ``Library._rail_seed`` is drawn once per *run*, which is the wrong
grain in both directions: the page reshuffles if the app is restarted and never
changes if it is not.  The seed here is ``(account_id, ISO week)``, settled by
Ian 2026-08-25 along with the deck's home in ``profiles.json``.

**Choosing a genre rebuilds the page rather than narrowing it.**  No genre
selected is the library's page; a genre selected is that genre's own page,
built from the labels its titles actually carry, with the fixed rows scoped to
it.  ``edition(..., genre=…)`` is the whole of that, and the one thing it must
not do is apply the containment split — see ``_theme_and_child``.

This module holds **no state**, but it does **write** one: dealing a new card
persists it through ``UserProfile.set_rail_deck``, which is a `profiles.json`
write and a `profile_changed`.  That happens at most once per rotating row per
week per world, and it cannot loop — `ExplorePage._on_profile_changed` compares
`live_account_id` and answers a same-account write with a repaint.
"""

from __future__ import annotations

import datetime
import math
import random
import zlib
from dataclasses import replace

from .collection import collection_spec
from .library import RAIL_CAP, LibraryQuery, RailSpec

#: §9.13's child/theme boundary, restated for the reader.  The number itself is
#: not applied here — ``Library.wikigenre_pool`` asks the vocabulary table,
#: which stores what ``match/write.py`` computed once at Match time.
CHILD_PCT = 70.0

#: The pool names the profile's rings are keyed by.  **Stable strings, because
#: they are written into ``profiles.json``**: renaming one silently resets that
#: deck for every account, which looks like the rotation glitching rather than
#: like a rename.
POOL_THEME = "theme"
POOL_CHILD = "subgenre"
POOL_DIRECTOR = "director"
POOL_DECADE = "decade"
POOL_ANNIVERSARY = "anniversary"

#: **A deck is per WORLD as well as per pool, and leaving that out was a real
#: defect.**  The library page and Horror's page and *TV, animated* all ask
#: ``POOL_THEME`` for a card, and their candidate lists are different sets — so
#: with one key between them, looking at a genre page and coming back
#: *permanently rewrote* the library page's rows for the rest of the week, and
#: pushed a label that is not even in the library page's deck into its ring.
#: That is precisely the reshuffling-under-the-user this module exists to stop,
#: arriving through the back door.
#:
#: The suffix is the query's own narrowing, and **not the hide flags or the
#: logged ids**: those change which titles are in a pool, not which pool it is,
#: and folding them in would reset a deck every time somebody ticked Adult.
def pool_key(pool: str, query: LibraryQuery) -> str:
    parts = [pool, query.media_kind]
    for value in (query.tv_category, query.genre, query.decade,
                  query.country, query.language, query.runtime_band):
        parts.append("" if value is None else str(value))
    return "|".join(parts)

#: Which round-number anniversaries are worth a rail, longest first so the rail
#: leads with the biggest one a year can claim.  Measured for 2026 against the
#: live library: 60 yrs (1966) 18 · 50 (1976) 17 · 40 (1986) 36 · 30 (1996) 47
#: · 20 (2006) 107 · 10 (2016) 123.  75 and 100 are here and reach 5 and 2
#: titles, so the floor drops them — which is the floor doing its job rather
#: than a list needing pruning.
MILESTONES = (100, 75, 60, 50, 40, 30, 20, 10)

#: What share of a **quality-ranked** pool is actually dealt from.  Half, and a
#: floor of `RAIL_FLOOR` so a small pool is not cut to nothing: 118 directors
#: gives a 59-card deck — over a year of weeks — and a four-label pool still
#: deals all four.
#:
#: **It is applied to the three pools whose order is a quality judgement and to
#: neither of the other two.**  Decades are ordered chronologically and
#: anniversaries by how long the milestone is; cutting either in half would
#: mean the 1950s and the 10-year birthday never appeared, which is not
#: "offering the better half", it is deleting the tail.  ``_decade`` says so in
#: its own comment and ``_anniversary`` now does too.
def deck_top(pool) -> int:
    from .library import RAIL_FLOOR

    return max(RAIL_FLOOR, (len(pool) + 1) // 2)


def week_key(today: datetime.date | None = None) -> str:
    """``"2026-W35"`` — the half of the seed that turns.

    ISO week, so the page turns over on a Monday and a week is always seven
    days; ``today.year`` would disagree with ``isocalendar()[0]`` in the last
    days of December and hand out a duplicate or a skipped week once a year.

    ``today`` is an argument and defaults to the real date **only at the top**,
    so every function under this one is pure and the smoke test can ask for
    week 35 and week 36 in the same process.
    """
    year, week, _day = (today or datetime.date.today()).isocalendar()
    return "%04d-W%02d" % (year, week)


def _seed(account_id: str, week: str, pool: str) -> int:
    """One shuffle per (account, week, pool).

    ``crc32`` and not ``hash()``: Python salts ``hash`` of a string per
    process, so a seed built from it would reshuffle every deck on every
    launch, which is precisely the bug ``Library._rail_seed`` has and this
    replaces.
    """
    return zlib.crc32(("%s|%s|%s" % (account_id, week, pool)).encode("utf-8"))


def rank_pool(candidates) -> list:
    """``Library``'s pool rows, best set first.

    ``(value, label, n, mean_rating, mean_votes)`` in, the same rows out.  The
    score is the mean rating of the set, nudged by how well known it is:
    ``mean_rating + log10(mean_votes)/10`` puts a director whose films average
    7.1 with a million votes each above one whose films average 7.2 with two
    hundred, and leaves the ordering alone everywhere the two agree.

    **The votes term is deliberately small.**  Made any larger it becomes a
    popularity sort and row 3 turns into row 7 with names on it; removed
    entirely, the top of every deck is whatever obscure thing happens to carry
    a 7.4.  ``log10`` rather than the raw number because votes span four orders
    of magnitude on this library and a linear term would make the mean rating
    decorative.
    """
    def score(row):
        _value, label, n, rating, votes = row
        popularity = 0.0
        if votes > 0:
            # ``votes`` is a mean over the set and can be below 1 on an unvoted
            # set, where log10 goes negative; the max keeps an unknown set at
            # "no bonus" rather than at a penalty, because unknown and bad are
            # different things and only one of them is a reason not to show it.
            popularity = max(0.0, _log10(votes)) / 10.0
        # ``-n`` third: between two sets that score the same, the bigger one is
        # the better rail.  ``label`` last so the order is total and a deck
        # cannot reshuffle itself between two runs over identical data.
        return (-(rating + popularity), -n, label)

    return sorted(candidates, key=score)


def _log10(value: float) -> float:
    return math.log10(value) if value > 0 else 0.0


def deal(candidates, seen, seed: int, top: int = 0, avoid: str = ""):
    """One card off a ranked, shuffled deck — or None when there is nothing.

    ``candidates`` is already ranked; ``seen`` is what this account has been
    dealt since the deck was last reshuffled.  The mechanism, and each clause
    of it matters:

    * **Take the top ``top``** of the ranked list, or all of it when ``top`` is
      0.  This is where "rank before you shuffle" actually bites — the deck is
      the *good* candidates, and the shuffle only decides their order.
    * **Shuffle once, deterministically**, on ``(account, week, pool)``.  The
      same week deals the same card however many times the page is rebuilt,
      which is what makes a filter change not a reshuffle.
    * **Skip what has been dealt.**  Not "pick at random and hope": that is the
      dice roll §9.13 rejects, and it repeats.
    * **An exhausted deck reshuffles and deals again**, so the caller can tell
      the difference — it gets a card back *and* a True for "reshuffle me",
      rather than silently getting nothing and drawing no rail at all.
      ``avoid`` is the card it just closed with, and skipping it is not
      decoration: the shuffle is seeded on the **week**, so the new permutation
      is genuinely new and its first card is uniform over the whole pool.
      Measured over 300 accounts against a six-card pool, without ``avoid``
      **16.8%** of reshuffles repeated the previous week's card immediately —
      exactly 1/n, and the one repeat a deck is supposed to make impossible.

    Returns ``(row, exhausted)``.
    """
    pool = list(candidates)
    if top:
        pool = pool[:top]
    if not pool:
        return None, False
    order = list(pool)
    random.Random(seed).shuffle(order)
    already = set(seen or ())
    for row in order:
        if row[0] not in already:
            return row, False
    # Every card has been dealt.  Reshuffle, skip what was just shown, and tell
    # the caller to forget the ring.
    for row in order:
        if row[0] != avoid:
            return row, True
    return order[0], True


class RailPool:
    """The nine rows, for one page state.

    Built per call rather than kept, for ``Library``'s reason: every pool here
    is one indexed ``GROUP BY`` over a few thousand rows, and a cache would
    need invalidating on exactly the events — Match republishing, a claim
    moving, a log entry landing — that this object has been arranged not to
    notice.
    """

    def __init__(self, library, profile=None, today=None, rated_ids=None):
        self._library = library
        self._profile = profile
        self._today = today
        #: ``account_id -> ordered media ids``, supplied by the page — row 9's
        #: ranking, and the fourth seam in the app of exactly this shape.
        #: A callable and not a `UserLog`, for the reason `tiles.py` takes
        #: `logged_for` and `tags_for` as callables: this module builds specs
        #: out of the *library* and must not learn the name of the file the
        #: household's ratings live in (§14).  ``None`` means nobody told us,
        #: which is not the same as "rated nothing" only in that it is not the
        #: user's fault; both give an empty row 9, which then falls under
        #: `RAIL_FLOOR` and is not offered.
        self._rated_ids = rated_ids

    # ------------------------------------------------------------ the seeds
    def _account_id(self) -> str:
        if self._profile is None:
            return ""
        return self._profile.live_account_id()

    def _deal_one(self, pool: str, query, candidates, top: int = 0):
        """This week's card for one rotating row, dealt at most once a week.

        **Stable within the week, and that is the property this method
        exists for.**  Every control change on Explore rebuilds every rail, so
        a deck that advanced on each call would hand out a new director every
        time a filter moved — the page reshuffling under the user, which is
        exactly the bug ``Library._rail_seed``'s once-per-*run* grain has and
        which §9.13 replaces with ``(account_id, ISO week)``.

        So: if the profile already holds a card for this week **and that card
        is still a candidate**, it is returned untouched and nothing is
        written.  "Still a candidate" is the clause that stops a stale card
        surviving a change of world — the same director dealt on the library
        page is not necessarily in Horror's pool, and a page that drew him
        anyway would show a rail of one film with a head that says six.
        """
        week = week_key(self._today)
        key = pool_key(pool, query)
        rows = list(candidates)
        state = (self._profile.rail_deck(key) if self._profile is not None
                 else {})
        held = state.get("key") or ""
        if state.get("week") == week and held:
            for row in rows:
                if row[0] == held:
                    return row
        row, exhausted = deal(
            rows, state.get("seen") or (),
            _seed(self._account_id(), week, key), top, held)
        if row is None:
            return None
        # **The ring is what has been seen, and the card just dealt joins it.**
        # An exhausted deck forgets everything EXCEPT that card, so the deck
        # that starts again cannot open on the film it just closed with.
        seen = ([] if exhausted else list(state.get("seen") or ()))
        if row[0] not in seen:
            seen.append(row[0])
        if self._profile is not None:
            self._profile.set_rail_deck(key, week, row[0], seen)
        return row

    # ------------------------------------------------------------- the rows
    def edition(self, query: LibraryQuery, genre: str | None = None) -> list:
        """The specs for this page, in §9.13's order.

        ``genre`` switches the page rather than narrowing it.  What changes:

        * the two label rows stop asking the vocabulary table about containment
          and take **anything with six titles once scoped** — §9.13 spends a
          whole indented paragraph on this and it is the most re-derivable
          mistake in the section;
        * they become rows 2 and 4 *of that genre*, and there are more of them
          than the unfiltered page has, not fewer — measured, Thriller has 46
          qualifying labels and Drama 72;
        * **the director row is dropped**, because scoped almost nobody clears
          six: Horror one, Crime one, Mystery and Thriller and Romance none.
          Its slot goes to a second label rail, which is why ``_labels`` is
          asked for two when a genre is set and one of each otherwise.

        **A caller must put the genre on ``query`` as well as passing it here**,
        and ``ExplorePage.apply_filters`` does: it is what makes the count line
        above the rails agree with them. ``genre_query`` is idempotent, so the
        two do not fight.
        """
        scoped = self.genre_query(query, genre)
        # **A world you could see all of is shown all at once**, and it is the
        # honest answer to §13's open row about a TV subcategory leaving a
        # count with no rails.  Anime is three owned titles; `animated` is
        # five; neither can clear the six-title floor, so under the nine rows
        # alone the page would read *3 Series* over nothing at all — which
        # §9.7 called honest and §13 called "looks broken", and both were
        # right.  §9.13 already settles the shape: *a 25-title Western page
        # that is one grid of 25 is correct rather than broken.*
        #
        # The threshold is the CAP and not the floor, because the cap is
        # exactly "more than one rail can hold": at or under it there is
        # nothing a set of rails could show that one rail does not.
        total = self._library.count(scoped)
        # §9.14 — the fixed last row, on every MOVIE page and on no TV page
        # (Ian, 2026-09-27: "doesn't exist on tv").  Both branches, because
        # a world small enough to be one rail still has the collection under
        # it; the page drops it when the scope leaves it empty.
        last = ([collection_spec()] if scoped.media_kind == "movie" else [])
        if total and total <= RAIL_CAP:
            return [RailSpec("everything", "Everything", "everything",
                             floored=False)] + last

        rows: list[RailSpec] = []
        rows.append(RailSpec("recent", "Recently added", "recent"))

        theme, child = self._labels(scoped, genre)
        if theme is not None:
            rows.append(theme)
        if genre is None:
            director = self._director(scoped)
            if director is not None:
                rows.append(director)
        if child is not None:
            rows.append(child)

        decade = self._decade(scoped)
        if decade is not None:
            rows.append(decade)
        rows.append(RailSpec("foreign", "Not in English", "foreign"))

        famous = RailSpec("famous", "The famous ones", "famous")
        rows.append(famous)
        anniversary = self._anniversary(scoped)
        if anniversary is not None:
            rows.append(anniversary)
        rated = self._rated_by_you(scoped)
        if rated is not None:
            rows.append(rated)
        return rows + last

    @staticmethod
    def genre_query(query: LibraryQuery, genre: str | None) -> LibraryQuery:
        """The world a genre page's rails, pools and count are all drawn from.

        **One object, used by every one of them**, which is the whole reason
        ``LibraryQuery`` grew a ``genre`` field on 2026-08-25.  A pool scoped
        by hand here and a rail scoped by a clause in ``library.py`` would be
        two answers to one question, and the page shows both at once — the head
        of a rail and the count above it.
        """
        if genre is None and query.genre is None:
            return query
        return replace(query, genre=genre or None)

    def _labels(self, query, genre):
        """Rows 2 and 4 — a theme and a child, or two labels on a genre page."""
        library = self._library
        if genre is None:
            themes = rank_pool(library.wikigenre_pool(query, child=False))
            children = rank_pool(library.wikigenre_pool(query, child=True))
            theme = self._deal_one(POOL_THEME, query, themes,
                                   deck_top(themes))
            child = self._deal_one(POOL_CHILD, query, children,
                                   deck_top(children))
        else:
            # **No containment, and this is the paragraph §9.13 wrote itself
            # to prevent being re-derived away.**  Nobody cares that `slasher`
            # belongs to Horror when there are fifty-two slashers among the
            # thrillers.  Scope, intersect, take anything with six — and split
            # the one ranked list in half so the two rows still differ.
            everything = rank_pool(library.wikigenre_options(query))
            half = max(1, len(everything) // 2)
            # **No ``deck_top`` on either half**, because the halves ARE the
            # cut: taking the top half of the top half would leave a genre
            # page dealing from a quarter of its own vocabulary.
            theme = self._deal_one(POOL_THEME, query, everything[:half])
            child = self._deal_one(POOL_CHILD, query, everything[half:])
        return (self._label_spec(POOL_THEME, theme),
                self._label_spec(POOL_CHILD, child))

    @staticmethod
    def _label_spec(pool: str, row):
        if row is None:
            return None
        # The key carries the pool.  The two decks are disjoint by
        # construction — by containment on the library page, and by the
        # half-split on a genre page — so this is belt and braces rather than a
        # live case; it costs one string and it is what stops a future third
        # label row, or a change to either split, being a silent collision.
        # ``rail_key`` is what tells two rails apart in a dict.
        return RailSpec("%s:%s" % (pool, row[0]), _title_case(row[1]),
                        "wikigenre", row[0])

    def _director(self, query):
        ranked = rank_pool(self._library.director_pool(query))
        row = self._deal_one(POOL_DIRECTOR, query, ranked, deck_top(ranked))
        if row is None:
            return None
        return RailSpec("director:%s" % row[0], row[1], "director", row[0])

    def _decade(self, query):
        # **Not ranked.**  A decade's mean rating says something about the
        # decade rather than about the rail, and ranking on it would deal the
        # 1970s for ever — so the deck is the decades in order and the shuffle
        # is the whole of the choice.  This is the one pool where "rank before
        # you shuffle" would be answering a question nobody asked.
        pool = sorted(self._library.decade_pool(query), key=lambda r: r[0])
        row = self._deal_one(POOL_DECADE, query, pool)
        if row is None:
            return None
        return RailSpec("decade:%s" % row[0], "%ss" % row[0], "decade", row[0])

    def _anniversary(self, query):
        """Row 8 — a round-number birthday the library can actually celebrate.

        The pool is *years*, filtered to the milestones this year makes, and
        the label states which one: ``1996 · 30 years``.

        **Not ranked, and not cut.**  Like ``_decade``, the shuffle is the whole
        of the choice: a milestone's length says something about the milestone
        rather than about the rail, so ordering by it and then dealing only the
        top half would mean the ten-year birthday never appeared.  The sort is
        kept only so that a *tie* between two years resolves the same way twice.

        ``year`` is coerced defensively because it is the one pool value read
        back as a number.  ``_pool`` returns strings and `matched_title.year` is
        a SQLite `INTEGER` column, which enforces nothing — and every other read
        in this file is inside a ``try``, so an un-numeric year here would take
        the whole Explore page down rather than costing one rail.
        """
        year_now = (self._today or datetime.date.today()).year
        wanted = {year_now - m: m for m in MILESTONES}
        pool = [row for row in self._library.year_pool(query)
                if _as_year(row[0]) in wanted]
        pool.sort(key=lambda r: -wanted[_as_year(r[0])])
        row = self._deal_one(POOL_ANNIVERSARY, query, pool)
        if row is None:
            return None
        years = wanted[_as_year(row[0])]
        return RailSpec("anniversary:%s" % row[0],
                        "%s · %d years" % (row[0], years),
                        "anniversary", row[0])

    def _rated_by_you(self, query):
        """Row 9 — **the household's own stars, since 2026-08-25.**

        It used to rank on ``imdb_rating`` under a head that says *Your*, and
        it needed ``exclude_ids`` against row 7 to stop the page carrying the
        same strip twice: the two overlapped at Jaccard **0.45** because they
        were two readings of one IMDb column.

        **The exclusion is gone with the column, and dropping it was a
        decision.**  Row 9's pool is no longer the library, it is the handful
        of titles this account has actually rated — it starts at zero and grows
        one film at a time.  Subtracting the forty most-voted titles from a
        small personal set is how a household that mostly rates famous films
        ends up with an empty row 9, silently, for a reason no one on screen
        could work out.  A title appearing in both rows is now a true thing
        about it (famous, and you liked it) rather than an artefact.  If the
        duplication ever grates, the answer is to exclude what row 7 actually
        *drew* — not to go back to ranking on IMDb.

        Returns ``None`` when nothing is rated, which is a rail with no titles
        rather than a rail with no reason: `RAIL_FLOOR` would drop it anyway,
        and answering `None` keeps `edition` from building a spec whose
        `rank_ids` is empty and whose SQL would then match everything.

        **``Hide → Logged`` takes the row away, and it says so here rather
        than letting the arithmetic do it.**  Everything rated is logged, so
        with that flag marked the rail's clause and the page's clause exclude
        each other and it can only ever come back empty — `RAIL_FLOOR` would
        then drop it and the user would watch a row vanish for a reason nothing
        on screen explains.  The flag did not use to touch this row because the
        row did not use to read the log.  Declining outright is the same
        outcome with the reason written down, and it is the only place in this
        file where a *hide* flag decides whether a rail exists at all — which
        is exactly why it is worth a paragraph.
        """
        if self._rated_ids is None or query.hide_logged:
            return None
        try:
            ids = tuple(self._rated_ids(self._account_id()))
        except Exception:
            return None
        if not ids:
            return None
        # Capped here rather than in the log: `RAIL_CAP` is how many a rail can
        # hold and the log has no business knowing it.  A JSON array of forty
        # ids is also the size the parameter was designed for (`:logged_ids`'
        # note in library.py) — the whole rated list could be thousands.
        return RailSpec("rated_by_you", "Your highest rated", "rated_by_you",
                        rank_ids=ids[:RAIL_CAP])


def _as_year(value) -> int:
    """A pool value read back as a year, or 0 for anything that is not one."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _title_case(label: str) -> str:
    """``"comedy horror"`` → ``"Comedy horror"``.

    Wikidata writes its labels lower case and a rail head is a name, so the
    first letter is raised and **nothing else is touched**: ``str.title()``
    would give ``Sword And Sorcery`` and ``Lgbtq-Related Film``, and ``upper()``
    is the head's own job — ``TileRow`` decides how a name is set.
    """
    text = str(label or "")
    return text[:1].upper() + text[1:]
