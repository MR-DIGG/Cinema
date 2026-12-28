"""The read layer over what the user actually owns — ``LAYOUT.md`` §10.2.

Build-order item 12, and the one thing standing between the two finished pages
and real titles.  ``Library`` reads ``matched_data.db`` — the snapshot Match
writes, one row per owned title — and hands back **rails**.  Nothing else in
the app opens a database.

**`Library` is not `Catalogue`, and the difference is the whole model.**
``online_data.db`` knows what titles exist in the world; this file knows what
the user has a copy of.  Explore is backed by this one (§16.7), so under the
owned-only assumption the running app never opens the eighteen-gigabyte
catalogue at all.  A `Catalogue` read layer is still owed; it is not this.

**No connection is held open, and that is a correctness rule rather than a
tidiness one.**  Match ends by ``os.replace``-ing a freshly built file over
``matched_data.db`` (``local_data/store.py :: publish``), and *on Windows
``os.replace`` fails if the target is open*.  Both job modules already say so
in their docstrings — it is why §11.4.3 gates the whole app to one data job at
a time.  That gate stops two **jobs** colliding; it says nothing about the app
itself holding a handle, because until this module existed nothing in the app
opened any of the three databases.  A `Library` that kept a connection would
therefore break Match at its final step, after a run that had done all its work
correctly, and it would read as "Match is broken".

The fix could have been "close on ``busy_changed``".  §16.7 already settled
which kind of answer to prefer, in the words it used to choose table prefixes
over schema aliases: *an alias rule is a discipline, a prefix is a property*.
Closing on a signal is a discipline somebody has to maintain for ever,
including in the code path added at one in the morning.  Opening per call is a
property that cannot be got wrong.  It costs about a hundred microseconds
against a four-megabyte file, roughly seven times per ``apply_filters()``,
which is noise beside a single repaint.

**Do not add a cache.**  Every query below is a single indexed scan over a few
thousand rows.  A cache would buy nothing measurable and would need invalidating
on exactly the event — Match republishing the file — that this module has just
been arranged not to notice.

**Do not move this onto a thread.**  ``local_data`` and ``online_data`` are
child processes because they are CPU-bound for minutes at a time.  This is a
few milliseconds of SQLite.  A thread would buy nothing and cost the
`QObject`-affinity problem §10.3 records against `UserProfile`.

**`local_data.db` is deliberately not attached yet.**  §16.7 describes `Library`
as reading it with the matches attached, and that is right for playback, which
needs `matched_title_file` → `local_file` → a path on disk.  Nothing in a rail
needs a path, so attaching a second file today would only add a second way for
the library to be unavailable.  The ``ATTACH`` arrives with playback.
"""

from __future__ import annotations

import collections
import contextlib
import json
import random
import sqlite3
import zlib
from dataclasses import dataclass, field, replace
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from . import theme
from .local_data.match import versions as episode_versions
from .local_data.match.parse import normalise, normalise_words
from .local_data.search_names import SOURCE_ORDER

#: How many titles a genre rail shows.  Drama alone is 1,676 owned movies, and
#: five rails at full length is some four thousand ``MediaTile`` widgets — slow
#: to build and heavy to hold for a strip that shows seven at a time.  A rail is
#: a sample of what you own, not an index of it; the count above the rails is
#: what states the real total.
RAIL_SAMPLE = 20

#: **A rail the page offers unprompted must hold at least six titles** — §9.13.
#:
#: Six is not a data threshold, it is a *geometry* one: at the reference width
#: ``RAIL_TRACK_W_REF`` 1238 over ``TILE_PITCH`` 164 is about seven and a half
#: tiles, so three tiles fill 40% of the track with both chevrons disabled,
#: which reads as a rail that failed to load rather than as a short one.
#:
#: **The reference width, deliberately.**  Since 2026-08-27 a rail is as wide
#: as the window, so on a 3440 display six tiles fill under a third of the
#: track and the argument above is weaker than the number it produced.  The
#: floor stays six anyway: it decides which rails Explore is willing to OFFER,
#: and a rail appearing or vanishing because somebody dragged a window edge
#: would be a worse fault than a sparse one.  Re-derive it against a different
#: width only as a deliberate data decision.
#:
#: **The second half of the rule is that a rail the user ASKED for has no floor
#: at all**, and it is already written down: §9.11 says a person with one owned
#: film gets a one-tile grid, "correct and must not be special-cased into a
#: message".  Being handed a director rail is not a request; clicking a
#: director is.  Nothing below applies this — ``RailPool`` does, because it is
#: the thing that offers rails unprompted.
RAIL_FLOOR = 6

#: **There is no ceiling; there is a cap** — §9.13, and the two are different.
#: A rail whose set exceeds the track is ranked and cut at forty, with the head
#: printing the *true* count: ``Drama · 1,683`` over forty tiles, and the head
#: opens all of them.  That is what makes the count line and the tiles stop
#: disagreeing — a capped rail says so, and every other rail shows everything
#: it has.
#:
#: This is what replaces ``RAIL_SAMPLE``'s twenty for every rail in §9.13's
#: model.  The twenty survives only for ``genre_rail``, which no page still
#: calls — see ``_genre_items``.
RAIL_CAP = 40

#: Filter's fifth dimension — §9.13.  Half-open minute bands, in the order the
#: submenu lists them.
#:
#: **A band and not a rail, and the distinction is the one §9.13 says was got
#: wrong once.**  *Filter = what you arrive already knowing.  Rail = what you
#: would never think to ask.*  "Something short, it's late" is arrived-already-
#: knowing.  As rails the runtime cuts would have had to be ranked and capped
#: at an arbitrary forty; as a filter they are exact, and they compose —
#: *Horror, under 90 minutes* is a question the page could not ask before.
#:
#: Measured on the live library 2026-08-25 (movies, of 4,143 with a runtime):
#: 981 · 2,235 · 776 · 151.
RUNTIME_BANDS = (
    ("under_90", "Under 90 min", 0, 90),
    ("90_120", "90 – 120 min", 90, 120),
    ("120_150", "120 – 150 min", 120, 150),
    ("over_150", "Over 150 min", 150, None),
)

#: Knuth's multiplicative constant.  Used below to turn an IMDb id into a
#: shuffled sort key **in SQL**, so the sample costs one query rather than
#: pulling every matching id into Python to shuffle it.
_MIX = 2654435761

#: A prime, and the modulus of that shuffle.  It is **smaller** than the highest
#: IMDb number in circulation — 44,378,504 in the real catalogue — so this folds
#: rather than permutes and two ids can land on the same key.  That is why the
#: ``ORDER BY`` has ``sort_title`` after it: the fold decides the shuffle and the
#: title breaks the ties, so the order is total either way.  Measured on the real
#: library, one colliding pair in 1,675 Dramas.
_MIX_MOD = 1000003


# ============================================================== the wash rule

def wash_index_for(media_id: str) -> int:
    """The wash a title paints with, derived from its id and nothing else.

    §6 generates every thumbnail from one integer and the project ships no
    image assets, so this function *is* the artwork.  It has to be derived
    rather than positional: ``MediaTile`` used to take ``index_base + i``, its
    place in the rail, which meant the same film was a different picture in the
    Watchlist rail and in the Drama rail — the exact opposite of what
    ``MediaRef``'s own docstring says the wash is for ("item *n* always resolves
    to the same picture, which is what makes a title recognisable across two
    rails").

    Derived from the **id** and not the title, because a title is editable and
    a re-matched film would change its picture.  ``tt0079944`` → ``79944``.
    Anything that is not an IMDb id — a ``matched_user_title`` row, or the
    ``placeholder-1`` a Top 4 pick left in ``profiles.json`` — falls back to a
    checksum, so this is total and no caller needs a null branch.
    """
    text = str(media_id)
    digits = text[2:] if text[:2] == "tt" else ""
    if digits.isdigit():
        n = int(digits)
    else:
        n = zlib.crc32(text.encode("utf-8", "replace"))
    return n % len(theme.WASH_HUES)


# ================================================================ the query

@dataclass(frozen=True)
class LibraryQuery:
    """Everything the Explore page's four pieces of state come to, in one object.

    Frozen, and passed whole rather than as seven arguments, because §9.5 is
    emphatic that **all filtering funnels through one call**: two controls each
    doing their own narrowing is how selecting Anime silently drops the Non-4K
    flag.  One object means adding a dimension is a field here and a clause
    below, not a new parameter on six call sites.

    ``media_kind`` is ``movie``/``tv`` — the **column's** spelling, not the
    toggle's.  ``SourceToggle.source()`` answers ``movies``/``tv``, one
    character apart, and that mapping happens in exactly one place
    (``ExplorePage._current_query``).  Two spellings of the same fact is a bug
    waiting to be written; one boundary that converts them is not.

    **``genre`` IS here now, and until 2026-08-25 this docstring said in bold
    that it never would be.**  The sentence it replaces read: *"``genre`` is
    not here.  §9.7 makes genre structural — it decides how many rails the page
    has — so a genre filter is expressed by asking for one rail instead of
    five, not by a clause."*

    §9.13 replaces that page.  A genre is a **mode**: no genre selected is the
    library's page, and a genre selected is that genre's own page — nine rows
    built from the labels its own titles carry, with the fixed rows scoped to
    it.  Nine rails cannot each be "one rail instead of five", so the scoping
    has to be a clause, and it has to be the clause every read already shares:
    a rail scoped one way beside a count scoped another is exactly the
    disagreement §10.2 spends a paragraph on.
    """

    media_kind: str = "movie"
    tv_category: str | None = None      # live_action | animated | anime
    #: See the class docstring.  **``option_scope`` drops it**, and that is
    #: required rather than merely consistent: ``genre_options`` is built out of
    #: the scope, so a scope that kept the genre would offer exactly the genre
    #: already chosen and leave no way back to any other.
    genre: str | None = None
    decade: int | None = None
    country: str | None = None
    language: str | None = None
    hide_adult: bool = True             # §9.3 — the one flag marked by default
    hide_non4k: bool = False
    #: The household's claims about ``is_adult``, as two id lists — §9.7's
    #: Modify mark.  **This is what replaces a ``has_override`` column.**  The
    #: file behind them holds only disagreements, so both are tiny by
    #: construction and can ride into the query as a parameter; a marker column
    #: on ``matched_title`` would be destroyed by every Match, would have to be
    #: written by the UI into the one file the UI does not write, and would
    #: fail *silently* when wrong — a title the household hid coming back with
    #: no error, which is the failure §10.2 keeps naming.
    #:
    #: Tuples and not sets, because this dataclass is frozen and therefore
    #: hashable, and because the order is what makes a query reproducible.
    tag_adult_yes: tuple = ()           # claimed adult
    tag_adult_no: tuple = ()            # claimed NOT adult, against the catalogue
    #: §9.3's third hide flag, and the last one to be applied — 2026-08-24,
    #: §19.5.  It reads **user data**, which no other flag does: the ids come
    #: from ``UserLog.logged_library_ids`` and ride in beside it.
    #:
    #: **The bool stays, and it is not redundant with an empty list.**  The
    #: flag is page state and the ids are data, so *"Logged marked, with an
    #: empty log"* has to stay expressible and is a different thing from *"not
    #: marked"* — the first is a filter that currently subtracts nothing and
    #: the second is no filter at all.
    #: One of :data:`RUNTIME_BANDS`' keys, or None — Filter's **fifth**
    #: dimension (§9.13), beside Genre, Year, Country and Language.
    #:
    #: **A band excludes ``runtime_min IS NULL``, and it does so because
    #: somebody decided to rather than because SQL compared false.**  Eleven
    #: owned titles have no runtime at all — 7 movies and 4 series.  ``NULL >=
    #: 90`` is NULL, not false, so *any* band drops them however the clause is
    #: written; the clause below says so out loud instead of letting it happen.
    #: They come back the moment the band is cleared, which is the honest
    #: behaviour: a title with no runtime cannot answer a question about
    #: runtime, and pretending it is short would be worse than leaving it out.
    #: §21.2 makes the same call for the picker's comb, deliberately and in the
    #: same direction.
    runtime_band: str | None = None
    #: Restrict to exactly these ids, or ``()`` for no restriction — §21.3's
    #: ``Watchlist`` switch, and the only field here that is an *inclusion*.
    #:
    #: **Scope is a switch and not a selector.**  Restricting to the watchlist
    #: *is* a subtraction, so the picker prints a cost figure under it like the
    #: other three and its column has one control type instead of two.  Making
    #: it a field here rather than a mode on the popup is what lets it go
    #: through ``count()`` unchanged — a cost figure that could not be counted
    #: the same way as the others would be the one number on the face that
    #: meant something slightly different.
    #:
    #: It also settles §21.13's "watchlist scope on an unowned title": the ids
    #: are matched against ``matched_title``, which only knows what you own, so
    #: an unowned entry does not appear.  Both the length and the 4K conditions
    #: come from that table and would be lies about a title it has never seen.
    #:
    #: A tuple, sorted by the caller, for ``logged_ids``' reason.
    only_ids: tuple = ()
    #: **The bool is not redundant with an empty tuple**, and the reason is
    #: exactly ``hide_logged``'s two fields below: *scoped to a watchlist that
    #: happens to be empty* has to stay expressible, and it is a different
    #: thing from *not scoped*.  The first is a shelf with nothing on it — so
    #: the odometer reads zero and §21.7's way out appears — and the second is
    #: the whole library.  Without this flag they are the same query, and an
    #: armed `Watchlist` switch on a fresh account hands you a title that is
    #: not on your watchlist while reading as armed: a control that says it is
    #: doing something and is doing nothing, which is the failure §21.3's cost
    #: figures exist to make impossible.
    scope_only: bool = False
    hide_logged: bool = False
    #: A **tuple**, and sorted on the way in — not because this dataclass is
    #: frozen (a frozenset is hashable and would sit here perfectly well) but
    #: for the reason ``tag_adult_yes`` gives above: the ORDER is what makes a
    #: query reproducible.  ``json.dumps(list(some_frozenset))`` has an order
    #: that varies per process, which would break ``LibraryQuery`` equality —
    #: and ``option_scope`` turns that equality on.
    logged_ids: tuple = ()

    def option_scope(self) -> "LibraryQuery":
        """The same world with every filter dimension cleared.

        What the four option lists are built from.  Source, subcategory and the
        hide flags survive; ``decade``, ``country`` and ``language`` do not.

        Keeping hide is what stops a dead end — with Adult marked, offering
        ``Adult`` in the genre list would offer a filter guaranteed to return
        nothing.  Dropping the other dimensions is what stops the cascade
        shifting under the pointer: the filters are single-select and clearing
        one is a single click, so a list that narrows as you pick costs more
        than it saves.
        """
        return LibraryQuery(
            media_kind=self.media_kind, tv_category=self.tv_category,
            hide_adult=self.hide_adult, hide_non4k=self.hide_non4k,
            # ``genre`` and ``runtime_band`` are filter dimensions and are
            # dropped with the other three, for the reason the docstring gives:
            # the lists must not shift under the pointer.  Genre's case is
            # stronger than that — see the field.  Neither is named here
            # because the default does it, and that is the trap: a sixth
            # dimension added to the dataclass is dropped from the scope by
            # *omission*, which is right about four times out of five and
            # silent the fifth.
            # ``logged_ids`` travels with ``hide_logged`` for the reason the
            # claims and the hide flags travel: an option list built without
            # them offers a filter the rails below it will not honour.  The
            # flag without the ids would be worse than either — a scope that
            # says it hides logged titles and hides none of them.
            hide_logged=self.hide_logged, logged_ids=self.logged_ids,
            # ``only_ids`` is a SCOPE and not a dimension — the picker's
            # Watchlist switch — so it survives here with the hide flags.  An
            # option list built without it would offer a filter the shelf
            # underneath will not honour, which is the same argument the two
            # lines above make.
            only_ids=self.only_ids, scope_only=self.scope_only,
            # The claims travel with the scope for the same reason the hide
            # flags do: an option list built without them would offer a filter
            # that the rails below it will not honour.
            tag_adult_yes=self.tag_adult_yes, tag_adult_no=self.tag_adult_no)


# ================================================================== the rail

@dataclass(frozen=True)
class RailSpec:
    """What a rail *is*, independent of what is currently in it.

    The point of naming this is the thing the user asked for: adding a rail
    should be one value, not a new code path.  ``RailSpec("genre:Western",
    "Western", "genre", "Western")`` and the rest is plumbing that already
    exists — which is also why a future "Recently added" rail is a spec and one
    ``SELECT``, with no page changes at all.

    ``rail_key`` is stable and unique; ``rail_title`` is what the head prints.
    They are separate because two rails can legitimately print the same word
    (a genre rail for Drama on Movies and on TV) and something has to tell them
    apart in a dict.
    """

    rail_key: str
    rail_title: str
    #: One of :data:`RAIL_KINDS`, or ``watchlist`` / ``recently_watched``,
    #: which come from the profile and arrive through ``hydrate_rail``.
    #:
    #: **§9.13 is affordable precisely because this field already existed.**
    #: The row model adds eight values and one ``SELECT`` behind each; it adds
    #: no widget, and ``TileRow``, the highlight band, the one-at-a-time rule
    #: and the four intents are untouched.  That is the promise this class's
    #: docstring made — "adding a rail should be one value, not a new code
    #: path" — being collected.
    rail_kind: str
    #: The genre, the label, the ``nconst``, the decade or the year — whatever
    #: the kind needs, as one string.  Empty for the kinds that need nothing
    #: (``recent``, ``foreign``, ``famous``, ``rated_by_you``).
    rail_value: str = ""
    #: Titles this rail must not show because a rail above it already did.
    #:
    #: **Measured, not decorative.**  Rows 7 (*The famous ones*, ranked on
    #: ``imdb_votes``) and 9 (*Your highest rated*, then also ranked on
    #: ``imdb_rating``) were both fixed rows, and on the live library their top
    #: forties overlapped at **Jaccard 0.45** — a page showing the same rail
    #: twice under two headings, which is the "arbitrary" complaint §9.13
    #: exists to answer.  Almanac's rule was that no two shelves on a page may
    #: be the same shelf; this is that rule, applied to the one pair that
    #: tripped it.
    #:
    #: **Row 9 no longer feeds this**, since 2026-08-25: it ranks on the
    #: household's own stars, so the overlap it had was an artefact of two
    #: rails reading one column and is gone with the column.  The field stays
    #: because the mechanism is general and the next pair of rails to collide
    #: will want it.
    #:
    #: A tuple, sorted by the caller, for ``tag_adult_yes``' reason: order is
    #: what makes a query reproducible, and this dataclass is frozen.
    exclude_ids: tuple = ()
    #: The ids this rail shows, **in the order it shows them** — the mirror of
    #: ``exclude_ids`` and the only *inclusion* on this class.
    #:
    #: It exists for one kind, ``rated_by_you``, and for a reason no other kind
    #: has: the ranking is not in the database.  ``star_halves`` lives in
    #: ``user_log.db``, which this module may not open (§14), so the order
    #: arrives already decided and the SQL's whole job is to keep it while the
    #: page's own scope still applies.  That last clause is why this is not
    #: simply ``hydrate_all`` on the ids: a rail must obey the source toggle
    #: and the hide flags like every other, and hydration would obey nothing.
    #:
    #: Ordered, so — unlike every other id tuple here — it is **not** sorted by
    #: the caller.  Two `LibraryQuery`-style reproducibility arguments do not
    #: apply: this rides on the spec, not the query, and its order is data.
    rank_ids: tuple = ()
    #: Whether :data:`RAIL_FLOOR` applies to this rail.
    #:
    #: **The floor is about rails the page OFFERS, not about rails that ARE the
    #: answer** — §9.13 and §9.11 say the same thing from two directions: an
    #: unrequested rail must earn its height, and a rail the user asked for has
    #: no floor at all.  ``RailPool``'s complete-library rail is the second
    #: kind: a world of five titles shown as five tiles is *correct*, and §9.13
    #: says so outright about a 25-title Western page being one grid of 25.
    #: Dropping it for being short would leave a count over an empty body,
    #: which is §13's own open row about a TV subcategory, made worse.
    floored: bool = True


@dataclass(frozen=True)
class RailItem:
    """One tile's worth of title.  The single row shape every rail yields.

    ``MediaTile`` renders one of these and knows nothing about where it came
    from, which is what lets Recently Watched, Watchlist and a genre rail be
    the same class — §9.7's rule that no page may special-case a tile, pushed
    one level down into the data.

    ``meta_text`` is composed here rather than in the tile so that the rule for
    what a movie's second line says versus a series' lives in one place.
    """

    media_id: str
    media_kind: str = "movie"
    title_text: str = ""
    meta_text: str = ""
    wash_index: int = 0
    year: int | None = None
    runtime_min: int | None = None
    season_count: int = 0
    episode_count: int = 0
    has_4k_copy: bool = False
    is_adult: bool = False
    #: True when the row came out of ``matched_title``.  False means the caller
    #: handed us a `MediaRef` for a title the library does not hold, and the
    #: fields above are the profile's own rather than the library's.
    #:
    #: **``hydrate_rail`` reads this and drops the False ones** (§9.7's "no
    #: unowned anything", 2026-08-24), so a rail never carries a tile that
    #: cannot do anything.  ``hydrate`` and ``hydrate_all`` still answer with
    #: them, because the Top 4 picker holds *slots* rather than a rail and a
    #: slot must keep printing the profile's own title for a film the library
    #: has forgotten — otherwise a rebuilt library silently blanks a line the
    #: user chose.  The Log page reads them for the same reason.
    owned: bool = True


@dataclass(frozen=True)
class Rail:
    """A spec, the items currently under it, and how many there really are."""

    spec: RailSpec
    items: tuple = ()
    #: Distinct owned titles in this rail's set, **before** :data:`RAIL_CAP`.
    #: Defaults to the number of items so a hand-built ``Rail`` — the profile's
    #: two, and every fixture — needs no third argument and is never capped.
    total: int = -1

    def __post_init__(self):
        if self.total < 0:
            object.__setattr__(self, "total", len(self.items))

    def __len__(self) -> int:
        return len(self.items)

    @property
    def is_capped(self) -> bool:
        return self.total > len(self.items)

    @property
    def head_title(self) -> str:
        """What the rail head prints — and the count only when it is capped.

        §9.13: *a capped rail says so, and every other rail shows everything it
        has.*  So ``Slasher film`` over 110 tiles prints its name, and
        ``Drama · 1,683`` over forty prints the true total — which is the whole
        point of the number.  Putting a count on an uncapped rail would say
        nothing the tiles do not already say, and would put a digit on every
        head on the page for the sake of two of them.
        """
        if not self.is_capped:
            return self.spec.rail_title
        return "%s · %s" % (self.spec.rail_title, "{:,}".format(self.total))


@dataclass(frozen=True)
class TitleCopy:
    """One *form* the user owns a title in — what a format bubble says.

    Not one per file, and the difference is the whole reason this type exists:
    per file is right for a film with a 4K remux beside a 1080p copy and
    catastrophic for a 62-episode series.  Rows are grouped by
    ``(resolution_class, hdr_format)`` across the title's ``main`` and
    ``episode`` files, so the film gets two bubbles and the series gets one
    reading ``1080p ×58`` — and grouping degenerates to per-copy wherever
    per-copy is what was meant.

    ``file_ids`` is carried because the bubble is the **playback** picker
    (LAYOUT.md §9.7): choosing a form chooses which files WATCH may open.
    """

    resolution_class: str = ""
    hdr_format: str = ""
    file_count: int = 1
    file_ids: tuple = ()
    #: §9.7d — set when the title holds episodes in more than one version
    #: (cropped and uncropped).  Then ``file_ids`` is a whole RUN of the
    #: series, one file per episode, so *next* stays on the version and an
    #: episode with only one version is in every run.
    version_key: str = ""
    version_label: str = ""

    #: Most capable first.  A bare ``sorted`` on the class name would put 4k
    #: after 1080p, which is the wrong end of the list to lead with.
    _RANK = {"4k": 0, "1080p": 1, "720p": 2, "sd": 3}

    def rank(self) -> tuple:
        return (self._RANK.get(self.resolution_class, 9),
                0 if self.hdr_format else 1)

    def label(self) -> str:
        """``4K HDR10`` · ``1080p ×58``.  The count only appears when there is
        more than one file behind the bubble, because ``×1`` says nothing."""
        if self.version_label:
            return self.version_label
        parts = [(self.resolution_class or "?").replace("4k", "4K")]
        if self.hdr_format:
            parts.append(self.hdr_format)
        text = " ".join(parts)
        return "%s ×%d" % (text, self.file_count) if self.file_count > 1 else text


@dataclass(frozen=True)
class PlayEntry:
    """One playable file — what the player page actually opens (§18).

    A ``TitleCopy`` is a *form* and may stand for sixty files; this is one of
    them, with the two facts a player needs that a bubble never carries: the
    assembled path on disk and this file's own duration.  ``season_number``
    and ``episode_number`` are the episode's identity for a series and
    ``None`` for a film — the same columns ``matched_title_file`` holds, under
    the same names, so the two cannot mean different things.

    ``duration_s`` is Probe's answer for **this file**, which for a series is
    the right denominator at last — the title's ``runtime_min`` is one
    episode's by IMDb's convention and the wrong one whenever episodes differ.
    """

    file_id: int
    media_path: str = ""
    duration_s: float | None = None
    file_role: str = "main"
    season_number: int | None = None
    episode_number: int | None = None
    part_number: int | None = None
    probe_signature: str = ""
    frame_width: int = 0
    frame_height: int = 0

    def episode_text(self) -> str:
        """``Season 2 · Episode 4``, or ``""`` for a film — the resume hero's
        and the player title band's second line, derived in one place."""
        parts = []
        if self.season_number is not None:
            parts.append("Season %d" % self.season_number)
        if self.episode_number is not None:
            parts.append("Episode %d" % self.episode_number)
        return " · ".join(parts)


@dataclass(frozen=True)
class TitlePerson:
    """One snapshotted credit — `matched_title_person`, one row.

    Ten of these come back per title and the band shows four; deciding *which*
    four is ``credits_rows``'s job and deliberately not this type's.
    """

    nconst: str
    person_name: str = ""
    person_role: str = ""
    person_character: str = ""
    person_ordering: int = 0


#: The two roles that mean *appeared in it*.  IMDb splits them by gender and
#: the distinction carries nothing a credits row wants, so every rule below
#: treats them as one.
CAST_ROLES = ("actor", "actress")

#: Credits IMDb keeps that somebody deciding what to watch does not want.
#: ``self`` is a documentary subject or a talk-show guest playing themselves;
#: ``archive_footage`` is often somebody who was dead before the film was made.
#: Both are credits in IMDb's sense and not in the useful one.
EXCLUDED_ROLES = ("self", "archive_footage")

#: How many directors the credits column will print before it moves on to the
#: cast.  **One, since 2026-08-26** — Ian asked for *the director first, the 4
#: actors*, and a five-row column cannot promise four actors while also
#: printing every director a film happens to have.  Raise it to restore the
#: old behaviour; nothing else in ``credits_rows`` has to change.
DIRECTOR_SLOTS = 1

#: The order roles may fill the column in, best first.  Anything unlisted sorts
#: after all of them and still prints its own name — a composer is a worse
#: fourth row than an actor and a better one than nothing.
_ROLE_RANK = {"director": 0, "actor": 1, "actress": 1, "writer": 2}


def credits_rows(people, limit: int = 5) -> list:
    """The band's credits column, from a title's snapshotted principals.

    Returns at most ``limit`` ``(person_name, label, nconst)`` triples:
    **ONE director, then cast in billing order, then whoever else is left.**

    *"the credits row should be the director first, the 4 actors"* — Ian,
    2026-08-26, and the cap is the whole of what that sentence changes.  Until
    then a film with two directors showed two directors and three actors; the
    second director is now dropped in favour of a fourth billed name.  It is a
    real loss on the films that have two — a Coen brothers picture credits one
    of them here — and it is what the column was asked for.  ``DIRECTOR_SLOTS``
    is the number, so restoring the old behaviour is one line and not a
    re-reading of this function.

    **A pure function of its argument, and that is the point.**  It needs no
    database, no widget and no library, so the ordering rule — which is where
    every edge case lives — was written and tested before a single row of
    ``matched_title_person`` existed.

    **Five rows since 2026-08-25**, because Ian asked for a director above four
    cast and took what it costs: 180 ÷ 5 is 36, which is under ``HIT_MIN`` 44,
    and `theme.py` §8.10 records the floor being lowered on purpose.  The
    column's WIDTH still has nothing to do with it, which is why this takes a
    count and not a size.

    **A film with a director and four billed actors now fits exactly**, which
    is the arrangement the whole change is for; a film with two directors still
    shows two directors and three actors, because the rank ordering is unchanged
    and only the number of slots moved.

    There is **no `+12 more` row**, because there is nowhere to send it: the
    person popup (§9.11) is per-person, not per-title, and inventing a
    full-credits surface to justify a link is the wrong way round.
    """
    ranked = []
    for i, p in enumerate(people or ()):
        role = str(getattr(p, "person_role", "") or "").strip().lower()
        if role in EXCLUDED_ROLES:
            continue
        name = str(getattr(p, "person_name", "") or "").strip()
        # A missing name drops the row rather than printing an `nconst`.  A
        # bare `nm0000206` is not a credit, it is the storage layer leaking.
        if not name:
            continue
        ranked.append((_ROLE_RANK.get(role, len(_ROLE_RANK)), i,
                       str(getattr(p, "nconst", "") or ""), name, role, p))
    # **Sorted by role, THEN by the order they arrived — which is IMDb's own
    # billing.**  The second key is what keeps the first-billed actor first
    # among actors; sorting on role alone would leave that to chance.
    ranked.sort(key=lambda r: (r[0], r[1]))

    seen, rows, directors = set(), [], 0
    for _rank, _i, key, name, role, person in ranked:
        # The cap is applied HERE and not in the sort, because the sort is what
        # decides *which* director wins — IMDb's own billing order — and this
        # only decides how many of them the column has room to say.
        if role == "director":
            if directors >= DIRECTOR_SLOTS:
                continue
            directors += 1
        # **A person credited twice is ONE row, taking the higher-priority
        # role** — a director who also acts is a director here.  IMDb lists
        # them once per category, and a duplicated name in a four-row column
        # reads as a bug.  The sort above is what makes "first wins" mean
        # "highest-priority wins" rather than "whichever IMDb listed first".
        if key and key in seen:
            continue
        seen.add(key)
        rows.append((name, _credit_label(role, person), key))
        if len(rows) >= limit:
            break
    return rows


def _credit_label(role: str, person) -> str:
    """The small line under a name.  Uppercased at paint time by ``T_MICRO``."""
    if role in CAST_ROLES:
        character = str(getattr(person, "person_character", "") or "").strip()
        return ("As %s" % character) if character else "Cast"
    # Anything else prints its own role, so a composer or a cinematographer
    # that reaches a row says what it is rather than being mislabelled cast.
    return (role or "Credit").replace("_", " ").title()


@dataclass(frozen=True)
class TitleDetail:
    """Everything the highlight band shows about one title (LAYOUT.md §9.7).

    A separate type from ``RailItem`` on purpose.  A rail asks for twenty of
    these at a time and needs a tile's worth; the band asks for exactly one and
    needs the genres, the languages, the rating and the owned forms — four more
    reads that no rail should ever pay for.

    The last two fields are the **profile's**, not the library's, and are
    filled by the page rather than here: ``matched_data.db`` knows nothing
    about what you are part-way through, and §10.2 is explicit that a profile
    must not be ``ATTACH``ed to the library to find out.
    """

    item: RailItem
    genres: tuple = ()
    languages: tuple = ()
    countries: tuple = ()
    imdb_rating: float = None
    copies: tuple = ()                  # TitleCopy, most capable first
    #: ``TitlePerson``, in IMDb's billing order, at most ten.  ``credits_rows``
    #: turns them into the four the band draws.
    people: tuple = ()
    #: ``(season_number, episode_number, episode_title, file_id)`` for a series,
    #: in watch order; empty for a film.  §9.7's picker.
    episodes: tuple = ()
    in_watchlist: bool = False
    resume_s: float = 0.0
    #: The profile's third fact (2026-09-07): which FILE the position is
    #: into — for a series, the episode the household is up to.  The band's
    #: picker opens on it (§9.7), and "Resume" is only ever said about it.
    resume_file_id: int = None
    #: §9.7d.  ``{file_id: {version_key: file_id}}`` for every file of an
    #: episode held in more than one version — each file maps to the whole
    #: set, its own included.  Empty for a title with no such episode, which
    #: is nearly all of them, and everything below then does nothing.
    versions: dict = field(default_factory=dict)
    #: What the one bubble says on an episode of such a title that has only
    #: one version: ``{file_id: "1080p"}``.
    plain_labels: dict = field(default_factory=dict)
    #: The profile's: which version this account last chose here, or "".
    chosen_version: str = ""

    # ------------------------------------------------- §9.7d's versions
    def file_in(self, file_id, file_ids):
        """``file_id``, or the same episode's file inside ``file_ids``."""
        if file_id is None or file_id in file_ids:
            return file_id
        for other in self.versions.get(int(file_id), {}).values():
            if other in file_ids:
                return other
        return file_id

    def same_episode(self, a, b) -> bool:
        if a is None or b is None:
            return False
        return int(a) == int(b) or \
            int(b) in self.versions.get(int(a), {}).values()

    def owns_file(self, file_id) -> bool:
        return any(self.same_episode(file_id, row[3]) for row in self.episodes)

    def copy_to_open(self, resume_file_id=None):
        """The copy a play that names none opens.

        The version this account chose, else the one that was paused, else
        the leading one.  A choice wins over the paused file because it is
        the later word: a pause on episode 207 says nothing about versions.
        """
        if not self.copies:
            return None
        if self.versions:
            for copy in self.copies:
                if self.chosen_version and \
                        copy.version_key == self.chosen_version:
                    return copy
            paused = self.versions.get(resume_file_id, {})
            for copy in self.copies:
                if resume_file_id is not None and \
                        paused.get(copy.version_key) == resume_file_id:
                    return copy
            return self.copies[0]
        if resume_file_id is not None:
            for copy in self.copies:
                if resume_file_id in copy.file_ids:
                    return copy
        return self.copies[0]

    def with_profile(self, in_watchlist: bool, resume_s: float,
                     resume_file_id=None,
                     chosen_version: str = "") -> "TitleDetail":
        return replace(self, in_watchlist=bool(in_watchlist),
                       chosen_version=str(chosen_version or ""),
                       resume_s=float(resume_s or 0.0),
                       resume_file_id=(int(resume_file_id)
                                       if resume_file_id is not None
                                       else None))

    def resumed_episode(self):
        """The ``(season, number, title, file_id)`` row the profile's resume
        names, or ``None`` — a film, no resume, or a file no longer owned."""
        if self.resume_file_id is None:
            return None
        for row in self.episodes:
            if self.same_episode(row[3], self.resume_file_id):
                return row
        return None

    @property
    def credits(self) -> list:
        """The five rows the band draws, from the ten it was handed.

        A property rather than a stored field so the ordering rule is applied
        where it is *read*: `tiles.py` must not import this module, and handing
        it a list it did not compute is what keeps the rule in one place.

        **The count is written here as well as in `credits_rows`' default**, and
        on 2026-08-25 they disagreed for one build: the rows went to five in
        `theme.py` and in the function's signature, and this call site kept
        handing over 4, so the band drew four rows in a five-row column and
        nothing failed.  Both say five now.  A literal that has to agree with
        another literal is a defect waiting for a quiet day.
        """
        return credits_rows(self.people, limit=5)

    def seasons(self) -> tuple:
        """The owned season numbers, ascending.  Empty for a film."""
        return tuple(sorted({s for s, _e, _t, _f in self.episodes}))

    def episodes_in(self, season: int) -> tuple:
        """This season's owned episodes, in order — **packed, with their real
        numbers.**  Own 1, 3 and 7 and the grid draws three cells reading
        1 · 3 · 7, not seven cells with four disabled.

        Settled 2026-08-24: *"Id rather it go straight from e1 to e3 if missing
        e2."*  It also removes a question the library could not answer — how
        long the season really is — because `matched_title.episode_count`
        counts owned FILES, not the season, and nothing here knows the rest.
        The gaps stay legible from the numerals themselves.
        """
        return tuple(e for e in self.episodes if e[0] == season)

    def first_episode(self):
        """The lowest-numbered owned episode of the lowest owned season, or
        ``None`` for a film.

        §9.7's reset rule: the picker starts here on every open, and forgets
        it on close.  ``episodes`` arrives ordered, so this is its head — the
        same answer ``play_entries`` would give, from the same ordering, which
        is what stops the picker and WATCH disagreeing about which episode the
        band is about.
        """
        return self.episodes[0] if self.episodes else None

    def meta_line(self, episode=None) -> str:
        """The band's one metadata line, uppercased at paint time by T_MICRO.

        Composed here for the same reason ``RailItem.meta_text`` is: the rule
        for what a film says versus what a series says belongs in one place,
        and it is not the same rule as the tile's — a tile has 150 px and this
        has 500, so this one can afford the rating and the genres.

        **Language lives at the END of this line, and it used to be a credits
        row.**  It was filler for an empty column and it cost a cast row every
        time the band opened; the column is people now (§9.7), so language
        moved here, last, where it elides first.  That is the right hierarchy —
        it is the least load-bearing thing on the line — and the genres drop
        from three to two to pay for it.

        **``episode`` puts `S2 E7 · NEGRO Y AZUL` at the HEAD**, because for a
        series the thing you are about to watch is the episode, not the show.
        A file with no snapshotted name prints `S2 E7` alone and the line is
        still correct.
        """
        it = self.item
        parts = []
        if episode is not None:
            season, number, name = (episode + ("",))[:3] if len(
                episode) < 3 else episode[:3]
            tag = "S%d E%d" % (int(season or 0), int(number or 0))
            parts.append(tag)
            if name:
                parts.append(str(name))
        if it.media_kind == "tv":
            span = str(it.year or "")
            if it.year and it.season_count:
                end = getattr(it, "end_year", None)
                span = "%d–%d" % (it.year, end) if end and end != it.year else (
                    "%d–" % it.year)
            if span:
                parts.append(span)
            if it.season_count:
                parts.append("%d SEASON%s" % (it.season_count,
                                              "" if it.season_count == 1 else "S"))
            if it.episode_count:
                parts.append("%d EPISODES" % it.episode_count)
        else:
            if it.year:
                parts.append(str(it.year))
            if it.runtime_min:
                parts.append("%d MIN" % it.runtime_min)
        if self.imdb_rating:
            parts.append("\u2605 %.1f" % self.imdb_rating)
        # Two genres, not three \u2014 the third was traded for the language that
        # left the credits column.
        parts.extend(self.genres[:2])
        # ``matched_title_language``, never ``media.language``: \u00a710.2 is
        # explicit that the collapsed column drops the second language of every
        # co-production.  Two of them, for the same reason the genres are two.
        parts.extend(self.languages[:2])
        return " \u00b7 ".join(str(x) for x in parts if x)


def _meta_text(row) -> str:
    """The tile's second line.

    Not specified anywhere in the design, so the rule is written down here.  A
    film states how long it is; a series states how long it *ran* and how much
    of it there is, because "97 MIN" against a show is either one episode or
    nonsense and the rail shows one tile per series (§9.7 — "Series", not
    "Episodes").
    """
    year, end_year = row["year"], row["end_year"]
    if row["media_kind"] == "tv":
        span = str(year or "")
        if end_year and year and end_year != year:
            span = "%d–%d" % (year, end_year)
        elif year and not end_year:
            span = "%d–" % year
        seasons = row["season_count"] or 0
        if not seasons:
            return span
        return "%s · %d SEASON%s" % (span, seasons, "" if seasons == 1 else "S")
    runtime = row["runtime_min"]
    if year and runtime:
        return "%d · %d MIN" % (year, runtime)
    if year:
        return str(year)
    return "%d MIN" % runtime if runtime else ""


def _item_from_row(row) -> RailItem:
    tconst = row["tconst"]
    return RailItem(
        media_id=tconst,
        media_kind=row["media_kind"] or "movie",
        title_text=row["title_text"] or "",
        meta_text=_meta_text(row),
        wash_index=wash_index_for(tconst),
        year=row["year"],
        runtime_min=row["runtime_min"],
        season_count=row["season_count"] or 0,
        episode_count=row["episode_count"] or 0,
        has_4k_copy=bool(row["has_4k_copy"]),
        is_adult=bool(row["is_adult"]),
        owned=True,
    )


# ================================================================ the SQL

#: Every column ``_item_from_row`` reads, in one place so the four queries that
#: build items cannot drift apart.
_ITEM_COLUMNS = """
    t.tconst, t.media_kind, t.title_text, t.year, t.end_year, t.runtime_min,
    t.season_count, t.episode_count, t.has_4k_copy, t.is_adult
"""

#: **"Does this title carry ``:genre``" — the one answer, in one place.**
#: The library's own row, or the household's addition.  Spliced into ``_WHERE``
#: so the count and the rails cannot drift: they already ask the question in
#: different shapes and a second copy of the union is exactly where a rail
#: would start showing a title the count above it had not counted.
#:
#: **The rail used to JOIN ``matched_title_genre`` and now tests membership
#: instead, and that is a rewrite rather than a wrapping.** A title the
#: household has *added* to a genre has no row in that table to join to, so no
#: parameter could have reached it.  The two are otherwise identical: a rail
#: asks about exactly one genre and ``(tconst, genre)`` is unique, so the join
#: produced exactly one row per matching title and was only ever filtering.
_HAS_GENRE = """
       (EXISTS (SELECT 1 FROM matched_title_genre g
                 WHERE g.tconst = t.tconst AND g.genre = :genre)
        OR t.tconst IN (SELECT value FROM json_each(:genre_added)))"""

#: **"Is this title Adult, as far as the app should believe" — the one answer,
#: in one place, ``_HAS_GENRE``'s shape.**  The household's claim stands in
#: front of the column and the COALESCE stays behind it (§9.7; the comment
#: below ``_WHERE`` says why it is two JSON arrays and not an ``ATTACH``).
#:
#: Split out of ``_WHERE`` on 2026-09-04 because a second reader needed the
#: same three lines: ``person`` (§9.11) lists every owned title one person
#: worked on, both kinds and no filters, so it cannot take ``_WHERE`` — but
#: it could still put an Adult title on screen while Hide → Adult was marked,
#: and did: Tinto Brass's popup showed eleven of them on the live library.
#: Two copies of a CASE is exactly how a popup drifts from the count.
_NOT_ADULT = """
        (CASE WHEN t.tconst IN (SELECT value FROM json_each(:tag_adult_yes))
                   THEN 1
              WHEN t.tconst IN (SELECT value FROM json_each(:tag_adult_no))
                   THEN 0
              ELSE COALESCE(t.is_adult, 0) END) = 0"""

#: The clauses shared by every read.
_WHERE = """
       t.media_kind = :media_kind
   AND (:tv_category IS NULL OR t.tv_category = :tv_category)
   AND (:decade      IS NULL OR t.decade      = :decade)
   AND (:country  IS NULL OR EXISTS (SELECT 1 FROM matched_title_country c
                                      WHERE c.tconst = t.tconst
                                        AND c.country = :country))
   AND (:language IS NULL OR EXISTS (SELECT 1 FROM matched_title_language l
                                      WHERE l.tconst = t.tconst
                                        AND l.language = :language))
   AND (:hide_adult = 0 OR """ + _NOT_ADULT + """)
   AND (:hide_non4k = 0 OR COALESCE(t.has_4k_copy, 0) = 1)
   AND (:hide_logged = 0 OR t.tconst NOT IN
        (SELECT value FROM json_each(:logged_ids)))
   AND (:runtime_lo IS NULL OR
        (t.runtime_min IS NOT NULL AND t.runtime_min >= :runtime_lo))
   AND (:runtime_hi IS NULL OR
        (t.runtime_min IS NOT NULL AND t.runtime_min <  :runtime_hi))
   AND (:exclude_ids = '[]' OR t.tconst NOT IN
        (SELECT value FROM json_each(:exclude_ids)))
   AND (:scope_only = 0 OR t.tconst IN
        (SELECT value FROM json_each(:only_ids)))
   AND (:genre IS NULL OR""" + _HAS_GENRE + """)
"""
# **``:genre`` moved INTO the shared clause on 2026-08-25, and the sentence it
# replaces said the opposite.**  It read: "``genre`` is deliberately absent —
# §9.7 makes genre structural, so a genre filter is expressed by asking for one
# rail instead of five, not by a clause."  That was true of the page §9.7
# described and is exactly what §9.13 deletes.  A genre is now a **mode**: no
# genre selected is the library's page, and a genre selected is that genre's
# own page, with all nine rows scoped to it.  Nine rails cannot each be "one
# rail instead of five", so the scoping has to be a clause, and it has to be
# this clause — a rail scoped one way beside a count scoped another is the
# disagreement §10.2 spends a paragraph on.
#
# ``option_scope`` drops it with the other dimensions, and that is **required**
# rather than consistent: ``genre_options`` builds the Filter → Genre list out
# of the scope, so a scope that kept the genre would offer exactly the genre
# already chosen and there would be no way back to any other.
# **The claim stands in front of the column, and the COALESCE stays behind it.**
# §9.7's Modify mark writes ``user_tag.db``; this CASE is the whole of how that
# file reaches a query.  Two JSON arrays rather than an ``ATTACH``: the file has
# a different lifetime and a different recovery story from the matches (§10.2
# refuses the same join for the profile), the arrays are tens of ids because the
# file stores only disagreements, and ``json_each`` costs one scan of a list
# that fits in a cache line.  The alternative — subtracting in Python, which is
# what §10.2 proposed for Hide → Logged — cannot work for either: ``count()``
# returns a NUMBER, and no amount of Python can subtract an id from an integer.
#
# **``:logged_ids`` borrows the shape and NOT that last sentence about size**
# (§19.5).  ``user_tag.db`` stores only disagreements, so the two claim lists
# are tens of ids by construction; the logged list is one row per entry the
# account has written and can be **three thousand**.  Still a linear scan of a
# small JSON array against an indexed table, and still nothing to worry about —
# but the cache-line sentence would be a lie about it, and this file does not
# keep those.  ``NOT IN`` rather than a ``CASE``: a log entry is not a claim
# about the title, it is a fact about the reader, so there is nothing for it to
# stand in front of.
# **The ``COALESCE`` on ``is_adult`` is load-bearing.**  ``NULL = 0`` is NULL,
# not false, so a title whose ``is_adult`` is NULL would fail this WHERE and
# vanish from every count and every rail under the *default* Hide setting —
# invisibly, with no error and a plausible-looking short list.  ``schema.py``
# declares ``is_adult INTEGER`` with no NOT NULL and no DEFAULT, and
# ``match/write.py`` passes the value through uncoerced; the only reason it
# cannot happen today is a ``COALESCE`` in the catalogue's ``assemble.py``,
# three files away.  Two words here is a cheaper guarantee than a rule somebody
# has to keep.
#
# The one on ``has_4k_copy`` changes **no** behaviour and is here for symmetry:
# NULL and 0 both fail ``= 1``, so a NULL is excluded either way.  It matters
# only if this clause is ever inverted into "hide the 4K ones", where the two
# would part company — which is exactly the edit that would not think to check.


#: §9.13's nine rows, as ``rail_kind`` → ``(extra WHERE, ORDER BY)``.
#: **This table is the whole of the row model's cost in this file**: eight
#: values and one clause each, spliced onto the ``_WHERE`` every other read
#: already shares.
#:
#: Two properties are load-bearing and both are easy to lose in an edit:
#:
#: * **Every clause is ANDed onto ``_WHERE``, never instead of it.**  §9.5 is
#:   emphatic that all filtering funnels through one call — a rail that built
#:   its own WHERE is how selecting Anime silently drops the Non-4K flag, one
#:   layer further down than the section that warns about it.
#: * **Every ORDER BY is a rank, and none of them is a threshold.**  "Votes ≥
#:   400,000" is 495 titles on this library — twelve times the cap — so the
#:   rail would be silently dropped and its whole kind would go missing from
#:   the page.  "The forty most-voted" is forty titles on any library, on any
#:   day.
#:
#: **There is no ``bounded`` flag any more — deleted 2026-09-27 on Ian's
#: call.**  Until then a third element marked ``recent``, ``famous`` and
#: ``rated_by_you`` as "defined by a rank rather than a set": ``rail_total``
#: answered ``limit`` for them without asking the database, so they were never
#: capped, their heads printed no number, and See all opened the same forty
#: the row already showed.  The argument was that *the forty most-voted* IS
#: the rail and a grid of four thousand would be a lie.  The person using it
#: disagreed: a head that says See all opens the whole rank, simple.  So every
#: kind counts its set, every set past forty is capped, and the head prints
#: the truth — ``Recently added · 1,658`` on the Drama page — which the popup
#: then opens.  The one real cost is the library page's *Recently added*
#: opening every owned film; measured at 1,237 tiles in 70 ms, so a few
#: hundred milliseconds, and if it ever drags the answer is a virtualised
#: ``TileGrid`` (``log_page.py`` already does this), not the flag back.
#:
#: ``sort_title`` breaks every tie, so a rail's order is total and a repaint
#: cannot reorder it.  ``NULLS`` are not spelled: SQLite sorts NULL first
#: ascending, so every ``DESC`` rank already puts unrated and unvoted titles
#: last, which is where they belong.
RAIL_KINDS = {
    # Row 1.  *The most recently added* is a rank over everything.  It needs build
    # item 27 to mean anything: before it, 4,240 of 4,298 titles shared one
    # ``added_at`` and there were three distinct values in the whole file.
    "recent": ("", "t.added_at DESC, t.sort_title"),
    # **Not one of §9.13's nine.**  It is what a world small enough to see all
    # of looks like: §9.13 says a 25-title Western page that is one grid of 25
    # is correct rather than broken, and this is the row that makes that true.
    # ``sort_title`` because a complete list is read rather than sampled — the
    # alphabetical order §10.2 originally wanted for a genre rail, which was
    # wrong for a capped rail and is right for an exhaustive one.
    "everything": ("", "t.sort_title"),
    # Rows 2 and 4.  **``wikigenre`` and not ``tag``**, in the kind exactly as
    # in the table.  §9.13's own table of rows spells this kind ``tag``, and
    # that spelling was deliberately not carried into the code: ``user_tag.db``
    # owns ``tag_def``/``tag_claim``, and item 28 already settled that one list
    # of genres must not be confusable with another.  A kind called ``tag``
    # reading a table called ``wikigenre`` is that confusion with an extra step.
    "wikigenre": ("""EXISTS (SELECT 1 FROM matched_title_wikigenre wg
                              WHERE wg.tconst = t.tconst
                                AND wg.wikigenre = :rail_value)""",
                  "t.imdb_votes DESC, t.sort_title"),
    # Row 3.  Movies only — measured: scoped to TV, **no** director in this
    # library has even three owned titles, and on a genre page almost nobody
    # clears six either (Horror one, Crime one, Mystery/Thriller/Romance none).
    # ``RailPool`` is what knows that; this just answers.
    "director": ("""EXISTS (SELECT 1 FROM matched_title_person p
                             WHERE p.tconst = t.tconst
                               AND p.nconst = :rail_value
                               AND p.person_role = 'director')""",
                 "t.imdb_votes DESC, t.sort_title"),
    "decade": ("t.decade = CAST(:rail_value AS INTEGER)",
               "t.year, t.sort_title"),
    # Row 6.  The value of the language dimension is its **tail** — 85% of this
    # library has an English row, so "English" is a near no-op and "not
    # English" is 627 movies.  ``NOT EXISTS`` and not ``language <> 'English'``:
    # the table has one row per language, so a film with English *and* Japanese
    # would pass the second test on its Japanese row.
    "foreign": ("""NOT EXISTS (SELECT 1 FROM matched_title_language l
                                WHERE l.tconst = t.tconst
                                  AND l.language = 'English')""",
                "t.imdb_votes DESC, t.sort_title"),
    "famous": ("t.imdb_votes IS NOT NULL",
               "t.imdb_votes DESC, t.sort_title"),
    "anniversary": ("t.year = CAST(:rail_value AS INTEGER)",
                    "t.imdb_votes DESC, t.sort_title"),
    # Row 9, rewired 2026-08-25.  **It used to rank on ``imdb_rating``, under a
    # head that says "Your".**  Nothing in it read the household's own ratings,
    # which had been in `user_log.db` since §17 — and the tell was in this file
    # the whole time: it needed ``exclude_ids`` against row 7 precisely because
    # two rails reading one IMDb column overlapped at Jaccard 0.45.  The old
    # clause and order were:
    #
    #     ("t.imdb_rating IS NOT NULL",
    #      "t.imdb_rating DESC, t.imdb_votes DESC, t.sort_title", True)
    #
    # **The set and the order both arrive from outside**, in ``spec.rank_ids``
    # — see ``RailSpec.rank_ids`` for why they cannot come from here.  The
    # ``ORDER BY`` reads the position back out of the same JSON array the
    # ``WHERE`` matched against, so the rail draws in the order the log ranked
    # and the page's own scope still narrows it.  ``key`` is ``json_each``'s
    # index, so it is the rank, and there is no second sort key: the log
    # already broke every tie before the ids got here.
    "rated_by_you": ("t.tconst IN (SELECT value FROM json_each(:rank_ids))",
                     "(SELECT key FROM json_each(:rank_ids) "
                     "WHERE value = t.tconst)"),
    # §9.14 — the Criter-Ian Collection, ``app/collection.py``.  The set is
    # ``rank_ids`` exactly as row 9's is, but the ORDER BY is not the list's
    # order: it is a permutation seeded once per run, so the row is shuffled
    # at boot, holds still across rebuilds, and See all continues the same
    # order past the cap.  ``:seed_mul`` and ``:seed`` are bound in
    # ``_rail_params`` for every kind and read by this one, the way
    # ``:rank_ids`` already is.
    #
    # **A run-random MULTIPLIER, not ``_genre_items``' fixed ``_MIX``.**  The
    # first cut reused that expression with only ``:seed`` varying, and the
    # smoke test caught what that is: adding a constant to a fixed product
    # only ROTATES one order — every run was the same sequence starting
    # somewhere else.  A random odd multiplier modulo the prime is a
    # different permutation per run, which is what "random order" means —
    # and ``_rail_params`` says why that multiplier is kept large.
    "collection": ("t.tconst IN (SELECT value FROM json_each(:rank_ids))",
                   "(CAST(SUBSTR(t.tconst, 3) AS INTEGER) * :seed_mul + :seed)"
                   " %% %d, t.sort_title" % _MIX_MOD),
}


def _params(query: LibraryQuery) -> dict:
    return {
        "media_kind": query.media_kind,
        "tv_category": query.tv_category,
        "decade": query.decade,
        "country": query.country,
        "language": query.language,
        "hide_adult": 1 if query.hide_adult else 0,
        "hide_non4k": 1 if query.hide_non4k else 0,
        "tag_adult_yes": json.dumps(list(query.tag_adult_yes)),
        "tag_adult_no": json.dumps(list(query.tag_adult_no)),
        # **These two are one edit with the clause above, and splitting them is
        # silent** (§19.5).  A clause added without its binding raises in
        # ``sqlite3`` — and every consumer of ``_WHERE`` swallows the raise:
        # ``count`` returns 0, ``_items`` and ``_options`` return [].  The page
        # would read *0 Movies* over no rails with empty filter lists, with
        # nothing in the log and no error anywhere, which looks exactly like a
        # working filter over an empty library.  It is the most deceptive
        # failure this file can produce, and it is why the smoke check asserts
        # a count that MOVED rather than a count that exists.
        "hide_logged": 1 if query.hide_logged else 0,
        "logged_ids": json.dumps(list(query.logged_ids)),
        # Filter's fifth dimension (§9.13).  Two bindings from one field, so
        # the open end of ``over_150`` is a NULL rather than a made-up ceiling
        # — a hard-coded 999 here would be a silent cap the day somebody owns
        # a longer cut, which is the failure §9.13 keeps naming.
        "runtime_lo": _band_bounds(query.runtime_band)[0],
        "runtime_hi": _band_bounds(query.runtime_band)[1],
        "only_ids": json.dumps(list(query.only_ids)),
        # One edit with the clause, never two — §19.5's warning, which this
        # pair is the third to inherit.
        "scope_only": 1 if query.scope_only else 0,
        # **The one binding that does NOT come from the query**, and the only
        # reason it is bound here is that every consumer of ``_WHERE`` shares
        # this dict: a clause with no binding raises in ``sqlite3``, and §19.5
        # records what that failure looks like from the outside — *0 Movies*
        # over no rails, with nothing in the log.  It belongs to the **rail**
        # (``RailSpec.exclude_ids``) rather than to the world being queried,
        # because the only thing that excludes by id is one rail declining to
        # repeat what the rail above it already showed — §9.13's rows 7 and 9,
        # which overlap at Jaccard 0.45 on the live library and would otherwise
        # be visibly the same rail twice.  ``_rail_items`` overrides it.
        "exclude_ids": "[]",
    }


def _band_bounds(band) -> tuple:
    """``"90_120"`` → ``(90, 120)``.  An unknown key is no band, not an error.

    Unknown rather than raising because the band travels through
    ``LibraryQuery`` from page state, and a page state that has gone stale —
    a submenu row that no longer exists — must narrow nothing rather than
    empty the library.  ``_prune_filters`` is what actually clears it.

    **A band that carries its own bounds is asked for them first**, and that
    branch is the picker's (§21).  The comb's three detents cut at 100 and 130
    minutes and Filter's four bands at 90 / 120 / 150 — deliberately different
    numbers, because a filter partitions the axis and a detent is where the
    library's own median falls.  Without this branch a comb detent would fall
    through to "unknown key", narrow nothing, and leave the odometer counting
    the whole library while the bracket said *Under 100* — which is the most
    deceptive failure that popup could have.
    """
    lo = getattr(band, "lo", _MISSING)
    if lo is not _MISSING:
        return lo, getattr(band, "hi", None)
    for key, _label, low, high in RUNTIME_BANDS:
        if key == band:
            return low, high
    # **And the same key parsed back out of the string, which is not
    # belt-and-braces.**  ``choose_popup._Band`` is a ``str`` subclass, so a
    # plain string equal to it compares equal AND hashes equal — and
    # ``LibraryQuery`` equality is what §21.13 nominates as the first cache key
    # to try.  Without this branch two queries that compare identical would
    # produce different SQL, which is the worst kind of cache to build on.
    text = str(band or "")
    if text.startswith(_COMB_BAND):
        parts = text[len(_COMB_BAND):].split("_")
        if len(parts) == 2:
            return (int(parts[0]) if parts[0] else None,
                    int(parts[1]) if parts[1] else None)
    return None, None


#: The prefix ``choose_popup._Band`` builds its key with.  Here rather than
#: there because this is the module that has to read it back.
_COMB_BAND = "comb_"


#: A sentinel, because ``None`` is a legal ``lo`` — an open-ended bracket.
_MISSING = object()


# ================================================================ the object

class Library(QObject):
    """What the user owns, and the rails made out of it.

    Reloadable in place for the same reason `UserProfile` is (§11.3): a binding
    made once at construction stays valid for the life of the app, so a page
    that holds a reference never has to be handed a new object after Match runs.

    Built by ``BootController`` on the **GUI thread** and only ``open()``-ed on
    the boot thread — the `QObject`-affinity rule §10.3 records against the
    profile applies identically here, and for the same reason: a signal from an
    object with a dead thread's affinity is delivered to nobody, which looks
    exactly like a UI that ignores the user.
    """

    #: The file changed underneath us — Match republished it.  Pages re-read
    #: their rails *and* their filter option lists.  §10.4's P18.
    library_changed = Signal()

    def __init__(self, data_dir=None, parent=None):
        super().__init__(parent)
        # The same seam ``UserProfile`` takes as ``path`` and ``ManageDataWindow``
        # as ``data_dir``.  Without it the smoke test would read whatever
        # library the person running it happens to have, and its assertions
        # would pass or fail by accident of their disk.
        # ``resolve()`` is not tidiness.  ``_read`` builds its URI with
        # ``Path.as_uri()``, which **raises** on a relative path — and
        # ``is_file()`` would have said True first, so a library that is right
        # there would report itself missing with nothing to say why.
        self._data_dir = (Path(data_dir).expanduser().resolve()
                          if data_dir is not None else None)
        self._available = False
        self._title_count = 0
        self._built_at = ""
        #: Why the library is unavailable, in one sentence, or empty.  Not
        #: displayed anywhere yet — §2 still has no error role, which is now the
        #: third feature to want one — but recorded rather than swallowed, so
        #: the answer exists when there is somewhere to put it.
        self._error = ""
        # Drawn once per run, so a rail's twenty are **stable within a session**
        # and different between sessions.  Without a fixed seed every repaint
        # would reshuffle the rail and tiles would move under the cursor; with a
        # hard-coded one you would see the same twenty Dramas for ever.
        self._rail_seed = random.randrange(_MIX_MOD)
        #: ``() -> ((genre, media_id), …)``, or None.  Set once by
        #: ``MainWindow`` to ``UserTags.genre_claim_pairs`` — see
        #: ``set_genre_claims``.
        self._genre_claims = None
        self._crop_swapped = None
        #: ``media_id`` → ``StillSource`` or ``None``.  The only memo on this
        #: object, and it earns it: ``still_source`` costs two connections, the
        #: four Top 4 slots are re-described on every profile write, and both
        #: Home and the picker describe them.  Cleared in ``open()`` — which is
        #: what ``reload()`` goes through — so a finished Match cannot leave a
        #: window pointing at a file id that no longer means the same file.
        self._still_source_cache = {}
        #: ``_one_video_ids``'s answer, or ``None`` before it is asked.
        self._one_video = None
        #: Whether ``matched_title_search_name`` is present.  Deliberately
        #: NOT in ``REQUIRED_TABLES``: a library published before the
        #: search index existed is perfectly usable, and every other query
        #: on this object works without it.  ``suggest_titles`` falls back
        #: to the substring match this replaced, which is worse and is not
        #: nothing.
        self._has_search_names = False

    # ------------------------------------------------------------------ paths
    def data_dir(self) -> Path:
        """Resolved late, and without creating anything.

        ``create=False`` for the same reason ``profiles_json`` takes it: merely
        asking the library where it would live must not mint
        ``%LOCALAPPDATA%\\Cinéma``.
        """
        if self._data_dir is None:
            from .local_data.paths import data_dir

            self._data_dir = Path(data_dir(create=False)).resolve()
        return self._data_dir

    def matched_db(self) -> Path:
        return self.data_dir() / "matched_data.db"

    # ------------------------------------------------------------------- open
    #: Every table a query below names.  ``open()`` checks for all of them, and
    #: that is the point: counting ``matched_title`` alone would call a library
    #: with no ``matched_title_genre`` **available**, and Explore would then
    #: print "4,116 Movies" over a blank page — a large confident number with
    #: nothing under it, which is a worse failure than saying there is no
    #: library.  A partial file is what a half-restored backup, or a newer
    #: Match's schema, actually looks like.
    REQUIRED_TABLES = ("matched_title", "matched_title_genre",
                       "matched_title_country", "matched_title_language",
                       "matched_meta")

    def open(self) -> None:
        """Find out whether there is a usable library, and how big it is.

        The boot step.  Everything it learns is a header read — it deliberately
        does **not** warm anything up, because there is no connection to warm.
        Every failure lands in the same place: unavailable, zero titles, and
        every accessor below answering empty rather than raising.  A missing
        library is the ordinary state of a fresh install, not an error, which is
        why ``_error`` is a sentence and not an exception.
        """
        self._available = False
        self._title_count = 0
        self._built_at = ""
        self._error = ""
        self._still_source_cache = {}
        self._one_video = None
        self._has_search_names = False
        try:
            with self._read() as con:
                have = {r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'")}
                missing = [t for t in self.REQUIRED_TABLES if t not in have]
                if missing:
                    raise ValueError(
                        "matched_data.db is missing %s" % ", ".join(missing))
                row = con.execute(
                    "SELECT COUNT(*) FROM matched_title").fetchone()
                self._title_count = int(row[0]) if row else 0
                self._built_at = self._meta(con, "built_at")
                self._has_search_names = (
                    "matched_title_search_name" in have)
                self._available = True
        except FileNotFoundError:
            # Not an error.  Nobody has run Match yet.
            self._error = ""
        except Exception as exc:
            # Deliberately every other exception, and the same posture
            # ``UserProfile`` takes: the input is a file produced by another
            # process that may have been interrupted, so the ways it can fail
            # are not knowable from here.  Unlike the profile, this one keeps
            # the sentence — the file is rebuildable, so there is no reason to
            # be quiet about it.
            self._error = str(exc)

    def error(self) -> str:
        """Why the library could not be read, or empty for "there isn't one"."""
        return self._error

    def reload(self) -> None:
        """Re-read the header and tell everyone.  What a finished Match costs."""
        self.open()
        self.library_changed.emit()

    def log_kind(self, item) -> str:
        """``movie`` or ``tv`` — which of the two logs a title belongs in.

        ``media_kind``, except that television which is only one video is a
        film (Ian, 2026-12-28).  A question about the *log*: the title stays
        where IMDb puts it everywhere else.
        """
        kind = getattr(item, "media_kind", "") or "movie"
        if kind == "tv" and item.media_id in self._one_video_ids():
            return "movie"
        return kind

    def _one_video_ids(self) -> frozenset:
        """The owned television titles that are one video, once per library.

        A special always is.  A miniseries is when it is held as a single
        video — no episodes, no parts; a second copy of it changes nothing.  A
        series never is, however little of it is owned: one stray *Doctor Who*
        file is not a film.  Only the catalogue tells those three apart, so
        without one every television title stays television.
        """
        if self._one_video is not None:
            return self._one_video
        found = set()
        try:
            with self._read() as con:
                whole = [r[0] for r in con.execute(
                    "SELECT t.tconst FROM matched_title t"
                    " WHERE t.media_kind = 'tv' AND NOT EXISTS ("
                    "  SELECT 1 FROM matched_title_file f"
                    "   WHERE f.tconst = t.tconst"
                    "     AND (f.file_role = 'episode'"
                    "          OR f.part_number IS NOT NULL))")]
            cat = sqlite3.connect(
                (self.data_dir() / "online_data.db").as_uri() + "?mode=ro",
                uri=True, timeout=1)
            try:
                for tconst in whole:
                    row = cat.execute("SELECT title_type FROM title"
                                      " WHERE tconst = ?", (tconst,)).fetchone()
                    if row and row[0] in ("tvSpecial", "tvMiniSeries"):
                        found.add(tconst)
            finally:
                cat.close()
        except (OSError, sqlite3.Error):
            # No catalogue, or one being rebuilt.  Not remembered, so the next
            # question asks again.
            return frozenset()
        self._one_video = frozenset(found)
        return self._one_video

    def is_available(self) -> bool:
        return self._available

    def title_count(self) -> int:
        """Every owned title, before any filter.  Not what Explore prints."""
        return self._title_count

    def built_at(self) -> str:
        return self._built_at

    @staticmethod
    def _meta(con, key: str) -> str:
        row = con.execute(
            "SELECT meta_value FROM matched_meta WHERE meta_key = ?",
            (key,)).fetchone()
        return str(row[0]) if row and row[0] is not None else ""

    # ------------------------------------------------------------ the handle
    @contextlib.contextmanager
    def _read(self):
        """A read-only connection, opened for one call and closed after it.

        **A ``contextmanager`` and not the connection's own ``with``.**  That
        one is a *transaction* manager: ``with sqlite3.connect(...) as con``
        commits or rolls back and leaves the handle wide open.  Used here it
        would defeat the entire point of the module docstring — the handles
        would accumulate for the life of the app and Match's ``os.replace``
        would fail exactly as if the connection had been deliberate.

        ``mode=ro`` is not decoration either.  It stops SQLite creating
        ``matched_data.db`` if it is missing — so asking an empty install for a
        rail does not leave a zero-byte file where Match expects to publish one
        — and it keeps this process off anything but a shared read lock.

        What it does **not** stop is the sidecars: ``publish()`` leaves the
        library in WAL mode, so every reader needs ``matched_data.db-shm`` and a
        read-only connection cannot remove them on close.  Two small files
        appear in the data folder and stay there.  That is expected, and it is
        not the thing the module docstring is about — a stale zero-byte ``-wal``
        does not stop ``os.replace``, and the next open of the replaced file
        reads the new data.

        The URI is built from ``Path.as_uri()`` because the data folder is
        called ``Cinéma``: a hand-built ``"file:" + str(path)`` puts a raw
        non-ASCII byte in a URI, and a Windows backslash in it as well.  It also
        requires an **absolute** path, which is why the constructor resolves.
        """
        path = self.matched_db()
        if not path.is_file():
            self._note_read_failure(FileNotFoundError(path))
            raise FileNotFoundError(path)
        try:
            con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        except sqlite3.Error as exc:
            self._note_read_failure(exc)
            raise
        con.row_factory = sqlite3.Row
        try:
            yield con
        except BaseException as exc:
            self._note_read_failure(exc)
            raise
        finally:
            con.close()

    def _note_read_failure(self, exc: BaseException) -> None:
        """Turn a failed read into a *state*, not just an empty answer.

        **``open()`` used to be the only thing that could set ``_available``,
        so the library could vanish under a running app and nothing said so.**
        Every accessor catches, answers ``0`` / ``()`` / ``[]`` / ``None`` and
        moves on — which is the right shape for an accessor and the wrong shape
        for a fact: unplug the drive the data folder is on, or let Match
        ``os.replace`` while a page is reading, and ``is_available()`` stayed
        ``True``, ``error()`` stayed empty, and Explore printed **0 Films** over
        no rails. That is indistinguishable from a filter matching nothing,
        which is the failure §19.5 already describes from the other end.

        One place rather than nine, because it lives in the context manager
        every read in this class goes through — the property ``_q``'s docstring
        says is worth protecting rather than tidiness.

        Only ``OSError`` and ``sqlite3.Error`` count. A ``ValueError`` raised by
        ``open()``'s own table check inside this block is not the file going
        away, and ``open()`` writes its own sentence for it a moment later.
        """
        if not isinstance(exc, (OSError, sqlite3.Error)):
            return
        self._available = False
        if isinstance(exc, FileNotFoundError):
            self._error = ("matched_data.db is not there. If the drive holding "
                           "your data folder was disconnected, reconnect it; "
                           "otherwise run Match in Manage Data.")
        else:
            self._error = "matched_data.db could not be read (%s)." % exc

    # ------------------------------------------------------------- the params
    def _q(self, query: LibraryQuery, genre: str | None = None) -> dict:
        """``_params`` plus the two bindings only a ``Library`` can supply.

        ``:genre_added`` is the household's *additions* to a genre — ids out of
        ``user_tag.db``, reached through the callable ``set_genre_claims``
        installs.  The module-level ``_params`` cannot build it, because it is a
        pure function of a query and this is a fact about a file.

        **Every read in this class goes through here**, and that is the property
        worth protecting rather than the tidiness: ``_WHERE`` names ``:genre``
        and ``:genre_added``, a clause without its binding *raises*, and every
        consumer of ``_WHERE`` swallows the raise — ``count`` returns 0,
        ``_items`` and ``_options`` return ``[]``.  §19.5 records what that
        looks like from the outside: *0 Movies* over no rails with empty filter
        lists, no log line and no error, which is indistinguishable from a
        working filter over an empty library.

        ``genre`` overrides the query's own, for the one caller that asks about
        a genre the page has not selected — ``count(query, "Drama")``.
        """
        params = _params(query)
        chosen = genre if genre is not None else query.genre
        params["genre"] = chosen or None
        params["genre_added"] = json.dumps(
            self._genre_added_ids(chosen) if chosen else [])
        return params

    # ------------------------------------------------------------- the count
    def count(self, query: LibraryQuery, genre: str | None = None) -> int:
        """Distinct owned titles passing ``query``.  What Explore's count prints.

        **This counts TITLES, and a rail lists them, and the difference is the
        whole subtlety §10.2 flags.**  A title carrying three genres must count
        once here; it may legitimately appear on three different rails.  Same
        fact, two questions — and getting them the same way round gives either
        a wrong total or a wrong number of rails.

        ``genre`` is now almost always ``None``: the page puts its genre on the
        query, where every other read sees it too.  The argument survives for
        callers asking about a genre the page has *not* selected.
        """
        if not self._available:
            return 0
        sql = "SELECT COUNT(*) FROM matched_title t WHERE " + _WHERE
        params = self._q(query, genre)
        try:
            with self._read() as con:
                row = con.execute(sql, params).fetchone()
                return int(row[0]) if row else 0
        except Exception:
            return 0

    # -------------------------------------------------------------- the rails
    def rail(self, spec: RailSpec, query: LibraryQuery,
             limit: int = RAIL_CAP) -> Rail:
        """The general form.  ``spec`` says which rail; ``query`` says which world.

        Every kind in :data:`RAIL_KINDS` is answerable from the library alone.
        Watchlist and Recently Watched are the profile's — their items arrive
        already chosen — so they come in through ``hydrate_rail``.  Dispatching
        here rather than making the page choose keeps the promise the spec is
        for: one call, whatever the rail turns out to be.

        **The rail is ranked and capped, never sampled** (§9.13).  What comes
        back is the top ``limit`` of a set whose true size rides on
        ``Rail.total``, so the head can print a number the tiles do not have to
        add up to.  ``_genre_items``' shuffle-in-SQL was the right answer to
        "show me twenty of 1,676 Dramas" and this model does not ask that
        question any more.
        """
        if spec.rail_kind == "genre":
            return Rail(spec, self._genre_items(spec.rail_value, query, limit),
                        self.count(query, spec.rail_value))
        if spec.rail_kind not in RAIL_KINDS:
            raise ValueError(
                "rail kind %r comes from the profile — use hydrate_rail()"
                % spec.rail_kind)
        items = self._rail_items(spec, query, limit)
        # ``len(items)`` and not ``limit``, so a bounded rail that came back
        # short — twelve famous titles in a filtered world — reports twelve and
        # is not marked capped.  Passing ``limit`` would make every such rail
        # claim a total it does not have and offer a drill into nothing.
        return Rail(spec, items, self.rail_total(spec, query, len(items)))

    def genre_rail(self, genre: str, query: LibraryQuery,
                   limit: int = RAIL_SAMPLE) -> Rail:
        """``library.genre_rail("Western", query)`` — the short way in."""
        return self.rail(genre_spec(genre), query, limit)

    def _genre_items(self, genre: str, query: LibraryQuery, limit: int) -> tuple:
        """``limit`` titles carrying ``genre``, sampled rather than sorted.

        **Why the ``ORDER BY`` is arithmetic and not ``sort_title``.**  §10.2
        writes this query as ``ORDER BY g.genre, t.sort_title``, which is right
        for a complete list and wrong for a capped one: the first twenty Dramas
        alphabetically are twenty films beginning with A, every session, and the
        rail stops being a way to find anything.  Multiplying the IMDb number by
        an odd constant modulo a prime is a permutation — a shuffle SQLite can
        sort on, so the sample costs one indexed query instead of pulling 1,676
        ids into Python.  ``_rail_seed`` moves it once per run.

        ``+ :rail_key_seed`` rather than one seed for the page: without it every
        rail would draw the *same* permutation and two rails sharing a title
        would always show it at the same depth.
        """
        params = self._q(query, genre)
        params["seed"] = (self._rail_seed
                          + zlib.crc32(genre.encode("utf-8"))) % _MIX_MOD
        params["limit"] = int(limit)
        sql = ("SELECT " + _ITEM_COLUMNS + """
              FROM matched_title t
             WHERE """ + _WHERE + """
             ORDER BY (CAST(SUBSTR(t.tconst, 3) AS INTEGER) * %d + :seed) %% %d,
                      t.sort_title
             LIMIT :limit""" % (_MIX, _MIX_MOD))
        return tuple(self._items(sql, params))

    # ------------------------------------------------- §9.13's nine row kinds
    def _rail_params(self, spec: RailSpec, query: LibraryQuery) -> dict:
        params = self._q(query)
        params["rail_value"] = spec.rail_value
        params["exclude_ids"] = json.dumps(list(spec.exclude_ids))
        # Bound for every kind and read by one, the way ``rail_value`` already
        # is: a kind's clause is chosen at call time, so a parameter only some
        # kinds mention still has to be in every dict that could carry it.
        params["rank_ids"] = json.dumps(list(spec.rank_ids))
        # The run's shuffle, for the ``collection`` kind (see its entry).
        # The multiplier is ``_MIX`` times an odd number from the seed, so it
        # is a unit modulo the prime AND large: a small multiplier over ids
        # that sit close together (a fixture's consecutive ones, a batch
        # matched the same day) never wraps and leaves them in id order.
        # The ``or _MIX`` covers the one seed whose odd number is the prime.
        params["seed"] = self._rail_seed
        params["seed_mul"] = ((_MIX * (2 * self._rail_seed + 1)) % _MIX_MOD
                              or _MIX)
        return params

    def _rail_items(self, spec: RailSpec, query: LibraryQuery,
                    limit: int) -> tuple:
        """The top ``limit`` of this rail's set, ranked by :data:`RAIL_KINDS`."""
        extra, order = RAIL_KINDS[spec.rail_kind]
        params = self._rail_params(spec, query)
        params["limit"] = int(limit)
        sql = ("SELECT " + _ITEM_COLUMNS + """
              FROM matched_title t
             WHERE """ + _WHERE
               + ("\n   AND " + extra if extra else "")
               + "\n ORDER BY " + order + "\n LIMIT :limit")
        return tuple(self._items(sql, params))

    def rail_total(self, spec: RailSpec, query: LibraryQuery,
                   limit: int = RAIL_CAP) -> int:
        """Distinct owned titles in this rail's set — what a capped head prints.

        **The same ``_WHERE`` and the same extra clause as ``_rail_items``, and
        that identity is the point.**  §9.13's whole reason for putting a
        number on a capped head is to stop the count and the tiles disagreeing;
        a total computed any other way would reintroduce the disagreement in
        the one place the user is looking at both at once.  ``count()`` cannot
        serve, because it knows nothing about a rail's own clause.

        **Every kind counts, since 2026-09-27.**  The rank-defined kinds used
        to answer ``limit`` here without a query, which is what kept their
        heads blank and their See all at forty; :data:`RAIL_KINDS` records
        the reversal.  ``limit`` is kept in the signature for its callers.
        """
        if not self._available or spec.rail_kind not in RAIL_KINDS:
            return 0
        extra, _order = RAIL_KINDS[spec.rail_kind]
        sql = ("SELECT COUNT(*) FROM matched_title t WHERE " + _WHERE
               + ("\n   AND " + extra if extra else ""))
        try:
            with self._read() as con:
                row = con.execute(sql, self._rail_params(spec, query)).fetchone()
                return int(row[0]) if row else 0
        except Exception:
            return 0

    def rail_ids(self, spec: RailSpec, query: LibraryQuery,
                 limit: int = RAIL_CAP) -> tuple:
        """Just the ids a rail would show — what ``exclude_ids`` is fed from.

        Its own method rather than ``tuple(i.media_id for i in rail.items)``
        because the caller that needs it (``RailPool``, building row 9 out of
        row 7) has no use for the hydrated items and would otherwise build
        forty ``RailItem``s to read one field off each.
        """
        if not self._available or spec.rail_kind not in RAIL_KINDS:
            return ()
        extra, order = RAIL_KINDS[spec.rail_kind]
        params = self._rail_params(spec, query)
        params["limit"] = int(limit)
        sql = ("SELECT t.tconst FROM matched_title t WHERE " + _WHERE
               + ("\n   AND " + extra if extra else "")
               + "\n ORDER BY " + order + "\n LIMIT :limit")
        try:
            with self._read() as con:
                return tuple(str(r[0]) for r in con.execute(sql, params))
        except Exception:
            return ()

    def _items(self, sql: str, params: dict) -> list:
        if not self._available:
            return []
        try:
            with self._read() as con:
                return [_item_from_row(r) for r in con.execute(sql, params)]
        except Exception:
            return []

    # --------------------------------------------------- the profile's rails
    def hydrate_rail(self, spec: RailSpec, refs) -> Rail:
        """A rail whose membership and order come from ``UserProfile``.

        Watchlist and Recently Watched are **not** library queries and must not
        become them: the profile decides what is in them and in what order —
        most-recent-first, or the order things were added — and the library only
        knows how to describe a title.  Sorting or sampling either of these
        would be answering a question nobody asked.

        **A ref the library does not recognise is DROPPED** — §9.7, 2026-08-24.
        This reverses what this method did until then, and the reversal is worth
        writing down, because the old behaviour was defended by an argument that
        sounded right and was not: *a watchlist holding a film you have no copy
        of is the ordinary case, it is what a watchlist is for.*

        **A watchlist here is a queue, not a wishlist.**  Cinéma plays files on
        your own disk.  You add a title you own and have not got round to; you
        do not add one you hope to acquire, because there would be nothing to
        play at the end of it — and ``ADD TITLE +`` could never have offered you
        one anyway, since it reads ``suggest_titles``, which knows only owned
        titles.  So an unrecognised ref is not a use case being cut off, it is
        **junk**: a title whose file was moved, renamed out of Match's reach, or
        deleted.  Drawing it shows the user a tile that cannot play, cannot be
        described, and opens a band with nothing in it.

        **Dropped, never deleted.**  ``profiles.json`` keeps the row, so
        re-acquiring the file or re-running Match brings the tile back by
        itself.  That is the right behaviour for a file that went missing, and
        the reason not to prune the profile — the rail is a *view*, and this is
        the view declining to draw something it has nothing to say about.

        **One query for the whole rail, not one per row.**  This is called from
        ``profile_changed``, which `UserProfile` emits after *every* write —
        including ``set_resume``, which playback writes on every pause.  A
        connection per ref put a 1,000-entry watchlist at half a second of GUI
        thread per pause; batched it is one open regardless of length.  There is
        no ``RAIL_SAMPLE`` here to bound it: a watchlist is as long as the user
        made it, and truncating one would be losing their data on screen.
        """
        # The filter is HERE and not in ``hydrate_all``, which the Top 4 picker
        # and the Log page also call: a slot and a log entry are about one named
        # title and must keep saying its name whether or not the library still
        # holds it.  Only a *rail* has the property that a tile it cannot
        # describe is a tile that cannot usefully be pressed.
        return Rail(spec, tuple(
            item for item in self.hydrate_all(r for r in refs if r is not None)
            if item is not None and item.owned))

    def hydrate_all(self, refs) -> tuple:
        """Many `MediaRef`s → many `RailItem`s, in **one** query.

        ``None`` in, ``None`` out, at the same index: the Top 4 picker's four
        slots are positional and an empty slot 2 is not the same picture as a
        three-item list.  ``hydrate_rail`` drops its Nones before calling, so a
        rail still never carries a hole.
        """
        refs = list(refs)
        rows = self._title_rows([str(getattr(r, "media_id", "") or "")
                                 for r in refs if r is not None])
        return tuple(None if r is None else self._hydrate_one(r, rows)
                     for r in refs)

    def item(self, media_id: str):
        """One owned title as a `RailItem`, or ``None`` — §9.10's title band.

        **``None`` and not a placeholder, which is the whole difference from
        ``hydrate``.**  That method describes a `MediaRef` the profile holds
        whatever the library knows, because a Top 4 slot has to draw something
        either way.  A band opened on a title the library has never heard of
        would be a name over an empty zone with a WATCH that plays nothing, so
        this tells the caller instead and the caller opens nothing.
        """
        key = str(media_id or "")
        row = self._title_rows([key]).get(key) if key else None
        return _item_from_row(row) if row is not None else None

    def hydrate(self, ref) -> RailItem:
        """One `MediaRef` → one `RailItem`.  Prefer ``hydrate_all`` in bulk."""
        media_id = str(getattr(ref, "media_id", "") or "")
        return self._hydrate_one(ref, self._title_rows([media_id]))

    def _hydrate_one(self, ref, rows: dict) -> RailItem:
        """**The library's wash wins where the library knows the title.**

        Both sides hold one: `MediaRef.wash_index` is stored in
        ``profiles.json`` and this module derives one from the id.  If the
        stored value won, a title could paint differently on Home and on
        Explore, which is the exact thing the wash system exists to prevent.  So
        the stored value is a *fallback*, and it earns its place — it is all
        there is for a title the library has never heard of.
        """
        media_id = str(getattr(ref, "media_id", "") or "")
        row = rows.get(media_id)
        if row is not None:
            return _item_from_row(row)
        try:
            stored = int(getattr(ref, "wash_index", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            stored = 0
        return RailItem(
            media_id=media_id,
            title_text=str(getattr(ref, "media_title", "") or ""),
            meta_text="",
            wash_index=stored,
            owned=False,
        )

    #: SQLite's default limit on host parameters is 999, so a very long
    #: watchlist is chunked rather than being handed one enormous ``IN``.
    _IN_CHUNK = 500

    def _title_rows(self, media_ids) -> dict:
        """``{tconst: row}`` for the ids the library holds.  Absent ids simply
        do not appear — the caller's fallback is what handles them."""
        wanted = [m for m in dict.fromkeys(media_ids) if m]
        if not self._available or not wanted:
            return {}
        found = {}
        try:
            with self._read() as con:
                for i in range(0, len(wanted), self._IN_CHUNK):
                    chunk = wanted[i:i + self._IN_CHUNK]
                    sql = ("SELECT " + _ITEM_COLUMNS
                           + " FROM matched_title t WHERE t.tconst IN (%s)"
                           % ",".join("?" * len(chunk)))
                    for row in con.execute(sql, chunk):
                        found[row["tconst"]] = row
        except Exception:
            return {}
        return found

    # **``primary_genres`` was here and is deleted** — 2026-08-24, §19.7.  It
    # answered ``{tconst: genre}`` with the alphabetically first of a title's
    # genres, for the Log page's ``GENRE`` column, and it said so in its own
    # docstring: *alphabetically first is arbitrary*.  That turned out to be
    # the reason the column went, and the method had exactly the one caller —
    # so this patch leaves ``library.py`` smaller than the Log page found it,
    # which is the right end for a method that existed to fill a cell nobody
    # wanted.  Struck in §16.9; do not reintroduce it for a second column
    # without answering the question the first one could not.

    # ---------------------------------------------------------- the probe
    #
    # **The first read this module makes outside ``matched_data.db``**, and it
    # is deliberately not an ``ATTACH``.  The module docstring reserves the
    # attach for playback, which needs a *path*; this needs one number, and
    # asking for it must not make the whole library unavailable when
    # ``local_data.db`` is absent or mid-Probe.  So it is two short reads on
    # two per-call connections — the first for the title's file ids, the
    # second for their durations — and either file missing answers ``None``.

    def local_db(self) -> Path:
        return self.data_dir() / "local_data.db"

    def probed_duration_s(self, media_id: str):
        """The longest probed length among the title's files, in seconds, or
        ``None`` when nothing about it has been probed.

        The **longest**, not the main file's: a series has no main file — every
        row is an ``episode`` — and a film with two copies has two mains.  What
        the Add screenshot window needs is the ceiling a timestamp may not
        pass, and the longest copy is the only one that is a ceiling for all
        of them.  Films with a ``sample`` row are unaffected: a sample is
        shorter by definition.

        **It is now one line over ``still_source``, and that is a bug fix.**
        This used to run its own ``MAX(duration_s)`` and return a bare number,
        which meant the cutter had to find the file itself — and a title with
        two copies would then validate a timestamp against the longer one and
        open whichever the second lookup happened to pick.  A time legal for a
        152-minute cut runs off the end of a 94-minute one, ffmpeg returns no
        frame, and the failure looks random.  One query answers both, so the
        two can no longer disagree.
        """
        found = self.still_source(media_id)
        return found.duration_s if found is not None else None

    def still_source(self, media_id: str, file_id=None):
        """The copy a still is cut from: id, path, length, signature, size.

        Returns a ``stills.StillSource`` or ``None``.  **The longest probed
        copy**, for ``probed_duration_s``'s reason — and the same row, so the
        ceiling a window validates against and the file a cutter opens are one
        fact rather than two lookups that are supposed to agree.

        Two short connections and no ``ATTACH``, which is the pattern
        ``_copies`` and the old ``probed_duration_s`` already set: the match is
        in ``matched_data.db`` and the file is in ``local_data.db``, and §3
        keeps the ``ATTACH`` for playback.  The path is reassembled from
        ``local_root.root_path`` and ``local_file.rel_path`` because §10.2
        stores it relative on purpose — an absolute path would make a drive
        letter change look like a library-wide deletion.

        Memoised until the library reloads.  Four slots are described on every
        profile write, and this runs twice per slot; ``open()`` clears it,
        which is the same seam ``reload()`` already goes through.

        ``file_id`` narrows the answer to **one exact file** — the resume
        hero's case (§18.9): its frame must come out of the episode and copy
        the position is into, and "the longest probed copy" of a series is a
        different file entirely.  ``None`` keeps the original behaviour, which
        is every caller that predates playback.
        """
        media_id = str(media_id or "")
        if not self._available or not media_id:
            return None
        cache_key = (media_id, file_id)
        if cache_key in self._still_source_cache:
            return self._still_source_cache[cache_key]
        found = self._still_source_uncached(media_id, file_id)
        self._still_source_cache[cache_key] = found
        return found

    def _still_source_uncached(self, media_id: str, file_id=None):
        from . import stills
        from .stills import StillSource

        try:
            with self._read() as con:
                file_ids = [int(r[0]) for r in con.execute(
                    "SELECT file_id FROM matched_title_file WHERE tconst = ?",
                    (media_id,))]
        except Exception:
            return None
        if file_id is not None:
            # The narrowed form still goes through the match first: a file_id
            # the title does not own answers None rather than cutting a frame
            # from whatever file happens to wear that id after a rescan.
            file_ids = [f for f in file_ids if f == int(file_id)]
        if not file_ids:
            return None
        path = self.local_db()
        if not path.is_file():
            return None
        try:
            con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        except Exception:
            return None
        try:
            best = None
            for i in range(0, len(file_ids), self._IN_CHUNK):
                chunk = file_ids[i:i + self._IN_CHUNK]
                row = con.execute(
                    "SELECT f.file_id, r.root_path, f.rel_path, f.duration_s,"
                    "       f.probe_signature, f.width, f.height"
                    "  FROM local_file f"
                    "  LEFT JOIN local_root r ON r.root_id = f.root_id"
                    " WHERE f.probe_status = 'ok'"
                    "   AND f.presence = 'present'"
                    "   AND f.duration_s IS NOT NULL"
                    "   AND f.file_id IN (%s)"
                    " ORDER BY f.duration_s DESC LIMIT 1"
                    % ",".join("?" * len(chunk)), chunk).fetchone()
                if row and row[3] is not None:
                    if best is None or float(row[3]) > float(best[3]):
                        best = row
            if best is None:
                return None
            duration = float(best[3])
            if duration <= 0:
                return None
            root_path, rel_path = best[1], best[2]
            full = str(Path(root_path) / rel_path) if root_path else str(rel_path)
            return StillSource(
                file_id=int(best[0]),
                path=full,
                duration_s=duration,
                # Probe's own stamp, read back rather than rebuilt from the
                # file's current size and mtime.  §9.7 keys the stills cache on
                # this exact column, and a still cut from a probe row must
                # invalidate on the same event that invalidates the row itself
                # — otherwise a re-encoded file drops its duration and keeps
                # its picture, which is the worse half of being stale.
                probe_signature=str(best[4] or ""),
                width=int(best[5] or 0),
                height=int(best[6] or 0),
                # This object is the only one that knows which data folder it
                # was opened against — the smoke test hands it a temporary one
                # — so it resolves the stills folder rather than leaving four
                # callers to fall back on the process default.
                still_folder=str(stills.still_dir(int(best[0]),
                                                  self.data_dir())),
            )
        except Exception:
            return None
        finally:
            con.close()

    # ------------------------------------------------------------- playback
    def play_entries(self, media_id: str, file_ids=()) -> tuple:
        """Every playable file behind a title, in watch order — §18.

        Returns a tuple of ``PlayEntry``: the title's ``main`` and ``episode``
        files that Probe marked ok and present, mains first, then episodes by
        ``(season_number, episode_number, part_number)``.  ``file_ids`` — a
        ``TitleCopy``'s, when the format bubble chose one — narrows the answer
        to that copy's files, which is what makes WATCH play the encode the
        bubble named rather than whichever ranks first.  Empty means every
        copy, and the caller picks.

        Two short connections and no ``ATTACH`` — the pattern ``still_source``
        and ``_copies`` set, kept on purpose: TEMP_CARRYOVER §6 records that
        "playback will need the ATTACH" was already wrong twice.  Either file
        missing answers ``()`` and the caller says *unplayable* instead of the
        library becoming unavailable.

        Not memoised.  A play is a click, not a per-paint read — the still
        cache exists because four slots are described on every profile write,
        and nothing plays four titles per write.
        """
        media_id = str(media_id or "")
        if not self._available or not media_id:
            return ()
        wanted = set()
        for f in file_ids or ():
            try:
                wanted.add(int(f))
            except (TypeError, ValueError):
                continue
        try:
            with self._read() as con:
                match_rows = {int(r[0]): r for r in con.execute(
                    "SELECT file_id, file_role, season_number,"
                    "       episode_number, part_number"
                    "  FROM matched_title_file"
                    " WHERE tconst = ? AND file_role IN ('main', 'episode')",
                    (media_id,))}
        except Exception:
            return ()
        ids = [f for f in match_rows if not wanted or f in wanted]
        if not ids:
            return ()
        path = self.local_db()
        if not path.is_file():
            return ()
        try:
            con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        except Exception:
            return ()
        entries = []
        try:
            for i in range(0, len(ids), self._IN_CHUNK):
                chunk = ids[i:i + self._IN_CHUNK]
                rows = con.execute(
                    "SELECT f.file_id, r.root_path, f.rel_path, f.duration_s,"
                    "       f.probe_signature, f.width, f.height"
                    "  FROM local_file f"
                    "  LEFT JOIN local_root r ON r.root_id = f.root_id"
                    " WHERE f.probe_status = 'ok'"
                    "   AND f.presence = 'present'"
                    "   AND f.file_id IN (%s)"
                    % ",".join("?" * len(chunk)), chunk)
                for file_id, root_path, rel_path, duration_s, sig, w, h in rows:
                    m = match_rows[int(file_id)]
                    full = (str(Path(root_path) / rel_path) if root_path
                            else str(rel_path))
                    entries.append(PlayEntry(
                        file_id=int(file_id),
                        media_path=full,
                        duration_s=(float(duration_s)
                                    if duration_s is not None else None),
                        file_role=str(m[1] or "main"),
                        season_number=(int(m[2]) if m[2] is not None else None),
                        episode_number=(int(m[3]) if m[3] is not None
                                        else None),
                        part_number=(int(m[4]) if m[4] is not None else None),
                        probe_signature=str(sig or ""),
                        frame_width=int(w or 0),
                        frame_height=int(h or 0),
                    ))
        except Exception:
            return ()
        finally:
            con.close()
        # Mains lead, episodes follow in season/episode/part order; an episode
        # row missing its numbers sorts last rather than first, because a file
        # Match could not place should never be what Play opens by default.
        big = 10 ** 9
        entries.sort(key=lambda e: (
            0 if e.file_role == "main" else 1,
            e.season_number if e.season_number is not None else big,
            e.episode_number if e.episode_number is not None else big,
            e.part_number if e.part_number is not None else big,
            e.file_id))
        return tuple(entries)

    def strip_source(self, media_id: str, file_ids=()) -> object:
        """The file §9.7's still strip cuts its five frames out of.

        Returns a ``stills.StillSource`` or ``None``.  ``file_ids`` is a
        ``TitleCopy``'s, so the strip follows the format bubble: pick the 4K
        bubble and the frames come out of the 4K encode, because the stills
        cache is keyed by ``file_id`` and those are a different file's.

        **It is one line over ``play_entries``, and that is the whole design.**
        The rule the strip needs for a series — the lowest-numbered episode of
        the lowest owned season — is not a new rule: it is exactly what
        ``play_entries`` already sorts to the front, because it is also the
        episode WATCH opens by default.  Deriving it a second time here is how
        the strip would end up showing frames from one episode while WATCH
        played another, which is the *two lookups that are supposed to agree*
        failure ``still_source`` was rewritten to close.

        ``still_source(media_id)`` on its own is the wrong call for this and
        the difference is invisible until it bites: it answers with the
        **longest** probed copy, which for a series means the longest EPISODE —
        an arbitrary one, and not the one the band is about to play.
        """
        entries = self.play_entries(media_id, file_ids)
        if not entries:
            return None
        return self.still_source(media_id, entries[0].file_id)

    # ------------------------------------------------------------ the detail
    #
    # One title, described completely, for the highlight band (§9.7).  Four
    # reads on the library plus one on ``local_data.db`` — an order of
    # magnitude more per title than a rail pays, which is exactly why this is a
    # separate call and not more columns on ``RailItem``.
    #
    # The local read follows ``probed_duration_s`` rather than the module
    # docstring's reserved ``ATTACH``: a second short connection, and either
    # file missing answers with what it has instead of making the whole library
    # unavailable.  The band degrades to "no bubbles" and stays useful.

    # --------------------------------------------------- what §9.7 claims about
    #
    # Two small reads that exist for the Modify mark (§9.7) and nothing else.
    # Both are here rather than in ``user_tags.py`` because they are questions
    # about ``matched_data.db``, and the rule that keeps this project's files
    # apart is that each one answers for itself.

    #: Every column a claim may shadow.  A whitelist and not a formatted
    #: identifier: this is the one method in the module that takes a column
    #: NAME from its caller, and a whitelist is the difference between a small
    #: accessor and a hole.
    SHADOW_COLUMNS = ("is_adult",)

    # -------------------------------------------------- the household's genres
    #
    # **A seam, and not a field on ``LibraryQuery`` — the one place this patch
    # departs from how ``tag_adult_yes`` travels, and the reason is worth
    # writing down.**  A hide flag is a question about a *set* the page has
    # already decided, so the page assembling it into the query is right.  A
    # genre is asked about in four shapes — one genre at a time (``count``,
    # ``_genre_items``), all of them at once (``genre_options``), and one
    # *title* at a time (``detail``) — and the last of those has no query to
    # ride on at all.  A callable that answers "every genre the household has
    # claimed" serves all four, cannot go stale between being built and being
    # used, and is the same shape ``set_owned_probe`` already takes in the
    # other direction.
    #
    # ``Library`` still imports nothing from ``user_tags``: it holds a
    # function, not an object, so the dependency stays one-way and the smoke
    # test can hand it a literal.

    def set_genre_claims(self, genre_claims) -> None:
        """``genre_claims() -> ((genre, media_id), …)``, or ``None`` for none."""
        self._genre_claims = genre_claims

    def _genre_pairs(self) -> list:
        if self._genre_claims is None:
            return []
        try:
            return [(str(g), str(m)) for g, m in self._genre_claims() if g and m]
        except Exception:
            # The same posture every read here takes: a claim source that
            # raises must leave the library answering the catalogue's own
            # answer, not answering nothing.
            return []

    def _genre_added_ids(self, genre: str) -> list:
        """The ids the household has put into one genre."""
        return sorted({m for g, m in self._genre_pairs() if g == genre})

    def owned_among(self, media_ids) -> set:
        """Which of these ids the library currently holds.

        A claim outlives the title it is about — delete the file, re-run Match,
        and the row is still there — so "the tag used most" has to mean *most
        titles you still have*, or a tag on forty deleted files would out-rank
        one on ten present ones.  One indexed read over a list of tens.
        """
        ids = [str(m) for m in media_ids if m]
        if not self._available or not ids:
            return set()
        try:
            with self._read() as con:
                return {r[0] for r in con.execute(
                    "SELECT t.tconst FROM matched_title t"
                    " WHERE t.tconst IN (SELECT value FROM json_each(?))",
                    (json.dumps(ids),))}
        except sqlite3.Error:
            return set()

    def title_flag(self, media_id: str, column: str) -> bool:
        """What the library itself says about one shadow column.

        The Modify mark needs it to decide whether a tick is a *disagreement*:
        ``UserTags`` stores a claim only when it differs from this, which is
        what keeps the file the size of the argument rather than the size of
        the library.  An unowned title answers False, which is also what
        ``COALESCE`` in ``_WHERE`` would make of a NULL.
        """
        if column not in self.SHADOW_COLUMNS:
            raise ValueError("not a shadow column: %r" % (column,))
        media_id = str(media_id or "")
        if not self._available or not media_id:
            return False
        try:
            with self._read() as con:
                row = con.execute(
                    "SELECT COALESCE(t.%s, 0) FROM matched_title t"
                    " WHERE t.tconst = ?" % column, (media_id,)).fetchone()
        except sqlite3.Error:
            return False
        return bool(row[0]) if row is not None else False

    def detail(self, media_id):
        """``TitleDetail`` for one owned title, or ``None`` if it is not owned.

        ``None`` is a real answer and the caller must handle it — §8 keeps a
        watchlist ``MediaRef`` the library does not recognise and calls that
        the ordinary case, so the band has to open on a title this file has
        never heard of.
        """
        media_id = str(media_id or "")
        if not self._available or not media_id:
            return None
        try:
            with self._read() as con:
                row = con.execute(
                    "SELECT " + _ITEM_COLUMNS + ", t.imdb_rating"
                    " FROM matched_title t WHERE t.tconst = ?",
                    (media_id,)).fetchone()
                if row is None:
                    return None
                item = _item_from_row(row)
                # **The band states the resolved answer, not the catalogue's.**
                # A genre the household added has to appear here or the meta
                # line contradicts the rail the tile is sitting in — the same
                # title, two surfaces, two answers.  Sorted after the union so
                # an added genre lands in the alphabet rather than at the end,
                # and de-duplicated because claiming a genre a title already
                # has is a no-op the file will not even store.
                genres = tuple(sorted(
                    {r[0] for r in con.execute(
                        "SELECT genre FROM matched_title_genre WHERE tconst = ?",
                        (media_id,)) if r[0]}
                    | {g for g, m in self._genre_pairs() if m == media_id}))
                languages = tuple(r[0] for r in con.execute(
                    "SELECT language FROM matched_title_language"
                    " WHERE tconst = ? ORDER BY language", (media_id,)) if r[0])
                countries = tuple(r[0] for r in con.execute(
                    "SELECT country FROM matched_title_country"
                    " WHERE tconst = ? ORDER BY country", (media_id,)) if r[0])
                # ``sample`` and ``extra`` are excluded: a bubble answers "what
                # can this play", and neither is something WATCH would open.
                file_ids = [int(r[0]) for r in con.execute(
                    "SELECT file_id FROM matched_title_file"
                    " WHERE tconst = ? AND file_role IN ('main', 'episode')",
                    (media_id,))]
                # The snapshot, never the catalogue.  `matched_title_person`
                # exists precisely so the band can name four people without
                # opening an 18 GB file (§9.7).  A library built before this
                # table existed simply has none, which the credits column
                # draws as an EMPTY column and not as an error.
                people = tuple(TitlePerson(
                    nconst=str(r["nconst"] or ""),
                    person_name=str(r["person_name"] or ""),
                    person_role=str(r["person_role"] or ""),
                    person_character=str(r["person_character"] or ""),
                    person_ordering=int(r["person_ordering"] or 0),
                ) for r in self._maybe(
                    con,
                    "SELECT nconst, person_name, person_role, person_character,"
                    "       person_ordering FROM matched_title_person"
                    " WHERE tconst = ? ORDER BY person_ordering", (media_id,)))
                # §9.7's picker: owned episodes only, in watch order.  Files
                # Match could not place a number on sort last rather than
                # first, the way ``play_entries`` orders them, so a picker
                # never opens on one.
                episodes = tuple(
                    (int(r["season_number"]), int(r["episode_number"]),
                     str(r["episode_title"] or ""), int(r["file_id"]))
                    for r in self._maybe(
                        con,
                        "SELECT season_number, episode_number, episode_title,"
                        "       file_id FROM matched_title_file"
                        " WHERE tconst = ? AND file_role = 'episode'"
                        "   AND season_number IS NOT NULL"
                        "   AND episode_number IS NOT NULL"
                        " ORDER BY season_number, episode_number, part_number,"
                        "          file_id", (media_id,)))
        except Exception:
            return None
        copies, versions, plain_labels = self._episode_versions(
            media_id, len(episodes))
        if versions:
            # Listed once each, by the leading version's file.
            leading = set(copies[0].file_ids)
            hidden = {f for f in versions if f not in leading}
            episodes = tuple(e for e in episodes if e[3] not in hidden)
            item = replace(item, episode_count=max(
                0, len(file_ids) - len(hidden)))
        return TitleDetail(item=item, genres=genres, languages=languages,
                           countries=countries,
                           imdb_rating=(row["imdb_rating"] if row["imdb_rating"]
                                        else None),
                           people=people, episodes=episodes,
                           copies=copies or self._copies(file_ids),
                           versions=versions, plain_labels=plain_labels)

    def person(self, nconst: str, scope: LibraryQuery | None = None):
        """One person, and every **owned** title they worked on — §9.11.

        Returns ``(person_name, roles, items)`` — the name as the snapshot
        spells it, the distinct roles they hold across those titles, and
        ``RailItem``s in the library's own sort order.  A person the library
        has never heard of answers ``("", (), ())``, which the popup draws as
        nothing rather than as an error.

        ``scope`` is read for exactly one thing: **Hide → Adult and the
        household's claims about it.**  Not ``_WHERE`` — the popup shows both
        kinds and obeys no filter, so the page's source toggle, decade and the
        other two hide flags would all be answering a question the popup never
        asks.  But Adult is not a filter, it is the app's one content gate, and
        until 2026-09-04 this was the only surface that ignored it: with Adult
        marked on Explore, a credits row on *Salon Kitty*'s director opened a
        grid of eleven titles the page behind it was hiding.  ``None`` keeps the
        old answer — everything — for a caller with no page state.

        **Owned titles only, and that is not a limitation to apologise for.**
        A full filmography means opening ``online_data.db``, which nothing
        outside Manage Data does — §9.10 measured what that file costs to query
        without an index on the column, at 3.01 s. And this popup is reached
        from a credits row on a title you own, so "what else of theirs do I
        have" is the question actually being asked.

        A person with one owned film gets a one-tile grid.  That is correct and
        **must not be special-cased into a message.**

        The read goes through ``ix_matched_person``, which is on ``nconst``
        precisely because the primary key already covers the other direction:
        the credits column asks *who is in this title* and this asks *what is
        this person in*, and only one of them is free without the index.
        """
        nconst = str(nconst or "")
        if not self._available or not nconst:
            return "", (), ()
        # The same three bindings ``_params`` makes for ``_WHERE``, and made
        # the same way, so a claim reaches this read exactly as it reaches the
        # count.  ``hide_adult`` is 0 for no scope, which makes ``_NOT_ADULT``
        # unreachable rather than evaluated against empty lists.
        params = {"nconst": nconst,
                  "hide_adult": 1 if scope is not None and scope.hide_adult
                  else 0,
                  "tag_adult_yes": json.dumps(
                      list(scope.tag_adult_yes) if scope is not None else []),
                  "tag_adult_no": json.dumps(
                      list(scope.tag_adult_no) if scope is not None else [])}
        try:
            with self._read() as con:
                rows = self._maybe(
                    con,
                    "SELECT p.person_name, p.person_role, " + _ITEM_COLUMNS +
                    "  FROM matched_title_person p"
                    "  JOIN matched_title t ON t.tconst = p.tconst"
                    " WHERE p.nconst = :nconst"
                    "   AND (:hide_adult = 0 OR " + _NOT_ADULT + ")"
                    " ORDER BY t.media_kind, t.sort_title", params)
        except sqlite3.Error:
            return "", (), ()
        name, roles, items, seen = "", [], [], set()
        for row in rows:
            name = name or str(row["person_name"] or "")
            role = str(row["person_role"] or "")
            if role and role not in roles:
                roles.append(role)
            # **One tile per TITLE, not per credit.**  A person who both wrote
            # and directed a film has two rows in `matched_title_person` and is
            # one entry in that film's grid; without this the same poster
            # appears twice and reads as a duplicate.
            if row["tconst"] in seen:
                continue
            seen.add(row["tconst"])
            items.append(_item_from_row(row))
        return name, tuple(roles), tuple(items)

    @staticmethod
    def _maybe(con, sql: str, params=()):
        """Run a read that a library built by an OLDER Match may not support.

        `matched_data.db` is rebuilt from scratch every run, so a user who has
        not re-run Match since these columns landed has a file without them —
        and a missing table or column must cost that user one absent credits
        column, not the whole band.  `sqlite3.Error` only: anything else is a
        bug in the query and should still raise.
        """
        try:
            return con.execute(sql, params).fetchall()
        except sqlite3.Error:
            return ()

    def set_crop_swapped(self, crop_swapped) -> None:
        """``crop_swapped(media_id) -> bool``: has the household said this
        title's cropped and uncropped labels are the wrong way round?  A
        callable for ``set_genre_claims``'s reason."""
        self._crop_swapped = crop_swapped

    def _episode_versions(self, media_id: str, episode_count: int) -> tuple:
        """``(copies, versions, plain_labels)`` for a title that holds an
        episode in more than one version, else ``((), {}, {})`` — §9.7d.

        The weighing is ``match.versions``' and not this module's.  Read from
        the two files on two connections, as ``play_entries`` does.
        """
        nothing = ((), {}, {})
        if episode_count < 2 or not self.local_db().is_file():
            return nothing
        try:
            with self._read() as con:
                placed = {int(r[0]): r for r in con.execute(
                    "SELECT file_id, season_number, episode_number,"
                    "       part_number, file_role FROM matched_title_file"
                    " WHERE tconst = ? AND file_role IN ('main', 'episode')",
                    (media_id,))}
            numbered = collections.Counter(
                (r[1], r[2], r[3]) for r in placed.values()
                if r[1] is not None and r[2] is not None)
            if not any(n > 1 for n in numbered.values()):
                return nothing                 # nearly every series, cheaply
            ids, rows = list(placed), []
            with contextlib.closing(sqlite3.connect(
                    self.local_db().as_uri() + "?mode=ro", uri=True)) as con:
                for i in range(0, len(ids), self._IN_CHUNK):
                    chunk = ids[i:i + self._IN_CHUNK]
                    for r in con.execute(
                            "SELECT file_id, rel_path, resolution_class,"
                            "       hdr_format, width, height, duration_s"
                            "  FROM local_file WHERE probe_status = 'ok'"
                            "   AND presence = 'present'"
                            "   AND file_id IN (%s)"
                            % ",".join("?" * len(chunk)), chunk):
                        m = placed[int(r[0])]
                        rows.append({
                            "file_id": int(r[0]), "rel_path": r[1],
                            "resolution_class": r[2], "hdr_format": r[3],
                            "width": r[4], "height": r[5],
                            "duration_s": r[6], "season_number": m[1],
                            "episode_number": m[2], "part_number": m[3]})
        except Exception:
            return nothing
        found = episode_versions.episode_versions(
            rows, bool(self._crop_swapped is not None
                       and self._crop_swapped(media_id)))
        if not found:
            return nothing
        by_id = {r["file_id"]: r for r in rows}
        heights = collections.defaultdict(collections.Counter)
        for keyed in found:
            for key, file_id in keyed.items():
                heights[key][int(by_id[file_id]["height"] or 0)] += 1
        versioned = {f for keyed in found for f in keyed.values()}
        # An unprobed or missing file is in no run, as ``play_entries`` would
        # refuse it anyway.
        single = [f for f in by_id if f not in versioned]
        copies = []
        for key in sorted(heights, key=episode_versions.rank):
            run = single + [episode_versions.nearest(keyed, key)
                            for keyed in found]
            copies.append(TitleCopy(
                resolution_class=key[1], hdr_format=key[2],
                file_count=len(run), file_ids=tuple(sorted(run)),
                version_key=episode_versions.key_text(key),
                version_label=episode_versions.label(
                    key, heights[key].most_common(1)[0][0])))
        versions = {}
        for keyed in found:
            named = {episode_versions.key_text(k): f for k, f in keyed.items()}
            versions.update({f: named for f in keyed.values()})
        plain = {f: episode_versions.label(
            ("", by_id[f]["resolution_class"], by_id[f]["hdr_format"] or ""),
            by_id[f]["height"] or 0)
            for f in single if by_id[f]["resolution_class"]}
        return tuple(copies), versions, plain

    def _copies(self, file_ids) -> tuple:
        """The distinct forms behind a set of files, most capable first.

        Grouped, never one per file — see ``TitleCopy``.  A file that has not
        been probed has no ``resolution_class`` and is skipped rather than
        grouped under an empty label: "I have not looked at this yet" and "this
        is standard definition" are different sentences and only one of them is
        a bubble.
        """
        if not file_ids:
            return ()
        path = self.local_db()
        if not path.is_file():
            return ()
        try:
            con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        except Exception:
            return ()
        forms = {}
        try:
            for i in range(0, len(file_ids), self._IN_CHUNK):
                chunk = file_ids[i:i + self._IN_CHUNK]
                rows = con.execute(
                    "SELECT file_id, resolution_class, hdr_format"
                    " FROM local_file WHERE probe_status = 'ok'"
                    " AND file_id IN (%s)" % ",".join("?" * len(chunk)), chunk)
                for file_id, res, hdr in rows:
                    if not res:
                        continue
                    key = (res, hdr or "")
                    forms.setdefault(key, []).append(int(file_id))
        except Exception:
            return ()
        finally:
            con.close()
        copies = [TitleCopy(resolution_class=res, hdr_format=hdr,
                            file_count=len(ids), file_ids=tuple(sorted(ids)))
                  for (res, hdr), ids in forms.items()]
        copies.sort(key=TitleCopy.rank)
        return tuple(copies)

    # ----------------------------------------------------------- §9.13's pools
    #
    # What ``RailPool`` builds its decks out of.  Each answers "which values of
    # this axis have at least ``floor`` owned titles **in this world**", so the
    # deck is rebuilt for a genre page rather than filtered down from the
    # library's — which is the whole of §9.13's "choosing a genre rebuilds the
    # page rather than narrowing it".
    #
    # **Each carries the numbers its ranking needs in the same row.**  §9.13
    # ranks a deck by "the mean ``imdb_rating`` and mean ``imdb_votes`` of the
    # owned titles in it", and fetching those per candidate afterwards would be
    # 127 queries where this is one.  It is also the difference between being
    # offered Villeneuve and being offered a director with eight
    # direct-to-video credits, which a count floor cannot express: at a floor of
    # eight the second one qualifies and the first does not.

    def _pool(self, sql: str, query: LibraryQuery, floor: int) -> list:
        """``[(value, label, n, mean_rating, mean_votes), …]`` for one axis."""
        if not self._available:
            return []
        params = self._q(query)
        params["floor"] = int(floor)
        try:
            with self._read() as con:
                return [(str(r[0]), str(r[1] if r[1] is not None else r[0]),
                         int(r[2]), float(r[3] or 0.0), float(r[4] or 0.0))
                        for r in con.execute(sql, params) if r[0] is not None]
        except Exception:
            return []

    #: Shared by all four pools below.  ``AVG`` skips NULLs, so a label whose
    #: titles are all unrated ranks at 0 rather than vanishing.
    _POOL_STATS = "COUNT(*) AS n, AVG(t.imdb_rating), AVG(t.imdb_votes)"

    def wikigenre_pool(self, query: LibraryQuery, floor: int = RAIL_FLOOR,
                       child: bool | None = None) -> list:
        """Rows 2 and 4's decks — themes when ``child`` is False, children when
        True, and the whole vocabulary when it is None.

        **``child`` is only ever passed on the unfiltered page**, and that
        restriction is the single most re-derivable mistake in §9.13, which
        spends a whole indented paragraph preventing it: *the containment rule
        applies only to the unfiltered page.*  Once a genre has been chosen,
        nobody cares that ``slasher`` belongs to Horror when there are
        fifty-two slashers among the thrillers — so a genre page asks for the
        whole vocabulary, scoped and intersected, and takes anything with six.

        The ``JOIN`` to ``matched_wikigenre`` is what supplies ``parent_genre``
        and ``containment_pct``; a label present in the join table but absent
        from the vocabulary table is one the floor rejected at Match time, and
        it is correctly invisible here — but visible to a genre page, which
        goes through ``wikigenre_options`` instead.
        """
        clause = ""
        if child is True:
            clause = " AND v.containment_pct >= 70"
        elif child is False:
            clause = " AND v.containment_pct < 70"
        return self._pool(
            "SELECT wg.wikigenre, wg.wikigenre, " + self._POOL_STATS + """
               FROM matched_title t
               JOIN matched_title_wikigenre wg ON wg.tconst = t.tconst
               JOIN matched_wikigenre v ON v.wikigenre = wg.wikigenre
              WHERE """ + _WHERE + clause + """
              GROUP BY wg.wikigenre HAVING n >= :floor""", query, floor)

    def wikigenre_options(self, query: LibraryQuery,
                          floor: int = RAIL_FLOOR) -> list:
        """The same deck **without** the vocabulary join — a genre page's rails.

        Separate from ``wikigenre_pool`` rather than a flag on it, because the
        two ask different questions of different tables and only one of them
        can answer at all when ``matched_wikigenre`` is empty.  A label the
        library-wide floor rejected can still clear it inside Thriller, and
        joining the vocabulary table here would throw exactly those away.
        """
        return self._pool(
            "SELECT wg.wikigenre, wg.wikigenre, " + self._POOL_STATS + """
               FROM matched_title t
               JOIN matched_title_wikigenre wg ON wg.tconst = t.tconst
              WHERE """ + _WHERE + """
              GROUP BY wg.wikigenre HAVING n >= :floor""", query, floor)

    def director_pool(self, query: LibraryQuery, floor: int = RAIL_FLOOR) -> list:
        """Row 3's deck — ``(nconst, name, n, …)``.

        ``MIN(p.person_name)`` and not ``p.person_name``: the name is
        denormalised onto every credit row, so grouping by ``nconst`` alone
        would leave SQLite to pick one arbitrarily.  They agree in practice and
        the aggregate says so on purpose.

        Measured on the live library on 2026-08-27, after the credit snapshot
        was widened to keep crew: **121 directors with six or more owned
        movies, covering 976 titles** — Spielberg 28, Honda 23, Rankin and Bass
        20 each.  **On TV the count is zero** and ``RailPool`` drops the row,
        which is the ordinary state rather than a fault.

        Those numbers were 0 and 0 until that day, and the cause was upstream
        of every line here: ``write.py`` snapshotted only a title's first ten
        principals, IMDb bills cast before crew, and the director therefore sat
        outside the slice on 4,122 of the 4,224 movies that have one.  The
        query was always right and had nothing to read.
        """
        return self._pool(
            "SELECT p.nconst, MIN(p.person_name), " + self._POOL_STATS + """
               FROM matched_title t
               JOIN matched_title_person p ON p.tconst = t.tconst
              WHERE """ + _WHERE + """
                AND p.person_role = 'director'
              GROUP BY p.nconst HAVING n >= :floor""", query, floor)

    def decade_pool(self, query: LibraryQuery, floor: int = RAIL_FLOOR) -> list:
        """Row 5's deck.  Eleven on the live library's movies, four on its TV."""
        return self._pool(
            "SELECT t.decade, t.decade, " + self._POOL_STATS + """
               FROM matched_title t
              WHERE """ + _WHERE + """ AND t.decade IS NOT NULL
              GROUP BY t.decade HAVING n >= :floor""", query, floor)

    def year_pool(self, query: LibraryQuery, floor: int = RAIL_FLOOR) -> list:
        """Row 8's deck, before the milestone filter ``RailPool`` applies.

        A pool of *years* and not of anniversaries, because which years are
        anniversaries depends on today's date and this file must not read a
        clock — a library that answered differently at midnight is a library
        whose smoke test passes by accident of when it runs.
        """
        return self._pool(
            "SELECT t.year, t.year, " + self._POOL_STATS + """
               FROM matched_title t
              WHERE """ + _WHERE + """ AND t.year IS NOT NULL
              GROUP BY t.year HAVING n >= :floor""", query, floor)

    # ------------------------------------------------------------- the picker
    def one_at_random(self, query: LibraryQuery, exclude=()) -> RailItem | None:
        """§21.8.1 — one qualifying title, or None when nothing qualifies.

        **The same ``_WHERE`` and the same ``_params`` as everything above, and
        that is the point of the method existing at all.**  §21.8 says the
        picker builds a ``LibraryQuery`` and hands it to the calls Explore
        already uses; a second WHERE clause assembled by hand inside the popup
        would be exactly the divergence §9.5 forbids, one layer down.

        ``ORDER BY RANDOM()`` scans, and that is fine here: it is one query per
        press of a button on a few thousand indexed rows, not a per-keystroke
        cost.  ``exclude`` is §21.13's no-repeat ring — an *exclusion* and not a
        seed, so the household asked for random and still gets random.
        """
        params = self._q(query)
        params["exclude_ids"] = json.dumps(sorted(exclude))
        sql = ("SELECT " + _ITEM_COLUMNS + """
                 FROM matched_title t
                WHERE """ + _WHERE + """
                ORDER BY RANDOM() LIMIT 1""")
        items = self._items(sql, params)
        return items[0] if items else None

    def runtime_histogram(self, query: LibraryQuery, lo: int, width: int,
                          bins: int) -> tuple:
        """§21.8.2 — ``(heights, without_runtime)``, both from one ``GROUP BY``.

        ``heights`` is ``bins`` counts.  Anything below ``lo`` clamps into
        bucket 0 and anything at or above the top clamps into the last, so the
        comb's final tick genuinely means *and everything past here* — measured,
        fourteen owned movies land there.  **A bin that silently swallows a tail
        is the failure §9.7 and §20 both keep finding**, so the last bin is
        labelled ``204+`` by the drawing and this is what makes that label true.

        ``without_runtime`` is returned rather than dropped because §21.2
        demands the eleven titles with no ``runtime_min`` fall out *because
        somebody decided to*, not because ``NULL < 100`` compared false.  The
        smoke test spends it: heights plus this equals ``count(query)`` with the
        bracket open, which is the one arithmetic that proves nothing leaked.

        ``lo``, ``width`` and ``bins`` are **arguments and not constants** for
        two reasons.  The tokens live in ``theme.py`` and this module does not
        import it — but more than that, TV needs a different scale entirely:
        ``runtime_min`` holds the *episode* length, so 141 of 148 series read
        "under 100" on the movie comb.
        """
        empty = (tuple([0] * max(0, int(bins))), 0)
        if not self._available or bins <= 0 or width <= 0:
            return empty
        params = self._q(query)
        # **Floats, and ``int()`` here was a real defect.** ``COMB_TV_BIN`` is
        # **1.5** — episode lengths cluster at 22, 24 and 44 minutes and a
        # 2-minute bin would flatten exactly that — and ``int(1.5)`` is 1.  The
        # SQL then bucketed TV at one minute a tick while ``bin_of`` bucketed
        # at one and a half, so a 44-minute episode drew at tick 38 and counted
        # at tick 25: the odometer including titles the bracket visibly
        # excluded, which is the "a bracket that says one thing and counts
        # another" failure §21.13 spends a paragraph preventing.
        params.update({"lo": float(lo), "width": float(width),
                       "last": int(bins) - 1})
        # ``CAST(... AS INTEGER)`` and not integer division, because ``:width``
        # is now a real: SQLite's ``/`` on a real is float division, and CAST
        # truncates toward zero.  ``MAX(…, 0)`` makes the negative side of that
        # truncation harmless — everything below ``lo`` clamps into bucket 0.
        sql = ("""
            SELECT MIN(MAX(CAST((t.runtime_min - :lo) / :width AS INTEGER),
                           0), :last) AS bucket,
                   COUNT(*)
              FROM matched_title t
             WHERE """ + _WHERE + """
               AND t.runtime_min IS NOT NULL
             GROUP BY bucket""")
        null_sql = ("SELECT COUNT(*) FROM matched_title t WHERE " + _WHERE
                    + "\n   AND t.runtime_min IS NULL")
        heights = [0] * int(bins)
        try:
            with self._read() as con:
                for bucket, n in con.execute(sql, params):
                    heights[int(bucket)] = int(n)
                row = con.execute(null_sql, params).fetchone()
                return tuple(heights), (int(row[0]) if row else 0)
        except Exception:
            return empty

    # ------------------------------------------------------- the option lists
    #
    # §9.4: derived from the data, never hard-coded, and rebuilt whenever the
    # source toggle switches.  All four are scoped to source, subcategory and
    # the hide flags — and deliberately **not** to the other active filters.
    #
    # Including hide is what stops a dead end: with Adult marked (the default),
    # offering `Adult` in the genre list would offer a filter guaranteed to
    # return nothing.  Excluding the other dimensions is what stops the cascade
    # shifting under the pointer — filters are single-select and clearing one is
    # one click, so a list that narrows as you pick costs more than it saves.

    def _options(self, sql: str, query: LibraryQuery, extra=None) -> list:
        if not self._available:
            return []
        params = self._q(query)
        if extra:
            params.update(extra)
        try:
            with self._read() as con:
                return [r[0] for r in con.execute(sql, params)
                        if r[0] is not None]
        except Exception:
            return []

    def genre_options(self, query: LibraryQuery) -> list:
        """Every genre this view could be filtered by — **the library's and the
        household's**.

        The one option list that unions, because it is the one axis a claim can
        add a value to.  Without it a household genre is a filter you can set
        and never reach: ``_prune_filters`` runs on every control change and
        clears any value its own option list no longer offers, so the filter
        would unset itself under the user's hand with nothing said.

        The claims are joined back to ``matched_title`` exactly like the
        library's own rows, so the scope still applies — a genre claimed only
        on titles this view hides does not appear, which is the same promise
        the other three lists make.
        """
        return self._options(
            """SELECT DISTINCT x.genre
                 FROM (SELECT g.genre AS genre, g.tconst AS tconst
                         FROM matched_title_genre g
                       UNION ALL
                       SELECT json_extract(j.value, '$[0]'),
                              json_extract(j.value, '$[1]')
                         FROM json_each(:genre_pairs) j) x
                 JOIN matched_title t ON t.tconst = x.tconst
                WHERE """ + _WHERE + " ORDER BY x.genre", query,
            {"genre_pairs": json.dumps([list(p) for p in self._genre_pairs()])})

    def country_options(self, query: LibraryQuery) -> list:
        return self._options(
            """SELECT DISTINCT c.country
                 FROM matched_title_country c
                 JOIN matched_title         t ON t.tconst = c.tconst
                WHERE """ + _WHERE + " ORDER BY c.country", query)

    def language_options(self, query: LibraryQuery) -> list:
        return self._options(
            """SELECT DISTINCT l.language
                 FROM matched_title_language l
                 JOIN matched_title          t ON t.tconst = l.tconst
                WHERE """ + _WHERE + " ORDER BY l.language", query)

    def decade_options(self, query: LibraryQuery) -> list:
        """Decades present, oldest first — §9.4's one exception, as integers.

        Three traps §9.4 names, all of which disappear by storing ``decade`` at
        match time (§10.2) and returning ints from here: only decades that exist
        appear, the order is chronological rather than alphabetical, and the
        filter is an indexed equality rather than a range scan.  The ``1990s``
        label is put on at display time by ``decade_label``.

        This also answers §13's open question with data rather than a guess.
        The real library runs 1910s–2020s for movies and 1960s–2020s for TV —
        twelve rows and seven.  Both fit the flyout, so **no ``pre-1950``
        floor**: a floor would collapse five real decades to hide nothing.
        """
        return self._options(
            "SELECT DISTINCT t.decade FROM matched_title t WHERE "
            + _WHERE + " ORDER BY t.decade", query)

    # ------------------------------------------------------- the suggestions
    #
    # §9.9: what both search bars offer as you type.  **Deliberately not called
    # ``search_titles``** — that name belongs to the query the search results
    # page will run (§9.10), and the two are different questions: this one is
    # capped at ``SUGGEST_LIMIT``, ranked for "did you mean", and thrown away
    # on the next keystroke.  One name for both would make the day somebody
    # calls the wrong one look like a page that lost most of its results.

    #: The match ladder, best first.  This IS what "better" means in this
    #: search, so it is written once, here, and the SQL below is only its
    #: spelling.  Each tier is a real query somebody typed at the old bar and
    #: got nothing back from:
    #:
    #: **Every example below was run against the live library and the tier it
    #: names is the tier that fired**, because the first draft of this comment
    #: guessed three of them and got all three wrong.
    #:
    #:   0  the whole name           ``dr no``            -> Dr. No
    #:   1  starts, on a word end    ``no country``       -> No Country for Old Men
    #:   2  starts, mid-word         ``godfa``            -> The Godfather
    #:   3  every word, whole        ``empire star wars`` -> Episode V
    #:   4  one run of the name      -- the old behaviour, kept as a tier
    #:   5  every word, a prefix     ``back fut``         -> Back to the Future
    #:   6  every word, anywhere     ``god fath``         -> The Godfather
    #:
    #: **Both "starts with" tiers sit ABOVE "holds all the words", and that
    #: order was the other way round for an hour.**  A person types a title
    #: from the front, so the last word of a half-typed query is a fragment --
    #: and "holds all the words" will happily satisfy that fragment with a
    #: one-letter word somewhere else in the name.  Measured: ``the c`` put
    #: *The Man from U.N.C.L.E.* first, because its unstripped key holds ``the``
    #: and ``c`` as whole words, over *The Cameraman*, which the query is
    #: literally a prefix of.
    #:
    #: **Tier 4 rarely fires, and that is not a reason to delete it.**  A
    #: contiguous run of a name usually spans whole words, and tier 3 has
    #: already caught it -- ``space odyssey`` against *2001: A Space Odyssey*
    #: comes back tier 3, not 4.  What is left for tier 4 is a run that starts
    #: mid-word.
    #:
    #: **Tier 4 does NOT make this ladder a superset of the substring bar**,
    #: and this comment claimed it did.  Twice.  What broke the claim was never
    #: a tier: ``normalise`` strips a leading article AND folds a word that is a
    #: roman numeral, so the index held *The Cameraman* only as ``cameraman``
    #: and ``the c`` matched nothing, and the query ``Godzilla v`` became
    #: ``godzilla 5`` and matched nothing either.  Both are fixed by indexing
    #: more spellings rather than by any tier -- see ``search_names.search_keys``
    #: and the ``key =`` line below.
    #:
    #: Swept afterwards over every front prefix and word run of all 4,447 titles
    #: -- **39,662 queries** -- the ladder loses a title the old bar found on
    #: **32**, and all 32 normalise to a single character (``2:``, ``A.``,
    #: ``'T``), refused by ``SUGGEST_MIN_CHARS`` rather than by the matching.
    #: That is a measurement about what is INDEXED, not about the ladder, and
    #: the honest thing to do with it is re-run the sweep rather than restate.
    #:
    #: **Tiers 1 and 2 are the same test split on a word boundary**, and the
    #: split is not fussiness.  ``star`` is a prefix of both ``star wars
    #: episode 4 a new hope`` and ``stardust``; without the split those tie and
    #: the tiebreak is IMDb votes.  A query that ends where a word ends is a
    #: stronger claim than one that stops in the middle of one, and the ladder
    #: has to be able to say so.
    #:
    #: **Tiers 3, 5 and 6 do not care what order the words came in**, which is
    #: the half of this that punctuation-folding alone would not have fixed: the
    #: old bar needed your query to be a contiguous run of the title, so
    #: ``star wars empire`` failed against a correctly spelled title.  629 owned
    #: titles carry a colon and most of them are a subtitle somebody would half
    #: remember.
    SUGGEST_TIERS = 7

    def suggest_titles(self, query_text: str, scope: LibraryQuery | None = None,
                       limit: int | None = None) -> tuple:
        """Owned titles matching ``query_text``, best first.  ``RailItem``s.

        **Every match comes back unless ``limit`` says otherwise** (Ian,
        2026-12-08).  The panel shows ``SUGGEST_LIMIT`` rows at a time and the
        arrow keys scroll on past them, so capping the list here would make the
        ninth-best match unreachable.  The remote screen still asks for a
        short list, so it passes ``limit``.

        **The year is searchable alongside the name** (Ian, 2026-12-08).  The
        word tiers (3, 5 and 6) match against the name with the year appended,
        so ``alien 1979`` finds *Alien*, ``1979`` lists that year's titles, and
        ``197`` is a prefix of all of the 1970s.  The "starts with" tiers stay
        on the name alone, so a title called *1917* still beats a film made in
        1917.

        **The row shape is ``RailItem`` and not a type of its own.**  A
        suggestion is a title out of ``matched_title`` exactly like a tile is,
        it comes through the same ``_item_from_row``, and the Top 4 picker turns
        the one the user chose straight into a `MediaRef` — which needs the
        wash index a bespoke three-field record would not carry.

        ``scope`` is a *page's* world, not a filter: it is put through
        ``option_scope()``, so source, TV subcategory and the hide flags apply
        and Filter's own dimensions do not.  Search is a way to *leave* the
        Explore page rather than a fifth filter on it (§9.9), so narrowing
        suggestions by the active decade would be answering the wrong question
        — but offering an Adult title on a page that hides them, or a series
        while the toggle says Movies, would be answering nobody's.  ``None`` is
        the Top 4 picker's case: everything owned, both kinds, no flags.

        **Matching is against ``matched_title_search_name``, never against the
        displayed title.**  Both sides go through ``match.parse.normalise``
        first, so the comparison happens after punctuation, accents, ``&``,
        apostrophes and roman numerals have been taken out of both.  This is the
        whole fix for the bug that started it: the stored string is ``Dr. No``,
        a person types ``dr no``, and ``'dr no'`` is not a substring of
        ``'dr. no'``.  See ``local_data/search_names.py`` for why the normalised
        form is stored rather than computed per keystroke.

        **The normalising IS the escaping, and that is why no ``ESCAPE`` clause
        survives here.**  ``normalise`` reduces its input to ``[a-z0-9 ]``, so a
        user typing ``%`` cannot get a wildcard into a pattern — the character
        is gone before any SQL is built.  ``_like_pattern`` still exists for the
        fallback below, which does not normalise; do not delete it thinking it
        is dead, and do not remove this paragraph, or the missing ``ESCAPE``
        reads as the bug it is the fix for.

        **An alias never outranks a real title.**  ``search_name_source``
        breaks ties *within* a tier and never across one, so an exact match on
        an alternate title still beats a loose match on a primary — but among
        equally good matches the film's own name wins.  Both directions matter:
        IMDb lists *Waif* as an alternate title for *The Kid*, and a search that
        answered ``waif`` with nothing would be as wrong as one that put *The
        Kid* above an exact hit.
        """
        text = " ".join(str(query_text or "").split())
        # **The query is transformed as LITTLE as possible, and the index
        # carries every spelling instead.**  No article strip, no roman fold —
        # just the punctuation, accents and case that both sides must lose.
        #
        # Both omissions are regression fixes and both had the same shape: a
        # transform that is right for a whole stored title is wrong for a
        # half-typed query.  Stripping the article made ``the c`` into ``c``,
        # under ``SUGGEST_MIN_CHARS``, blanking the panel three keystrokes into
        # *The Cameraman*.  Folding roman numerals made ``Godzilla v`` into
        # ``godzilla 5``, which returned nothing where the old bar returned
        # eleven Godzilla films.  ``search_names.search_keys`` is the other
        # half of this sentence; the two must be read together.
        key = " ".join(normalise_words(text, strip_article=False))
        words = key.split()[:theme.SUGGEST_WORD_MAX]
        # **The minimum is counted on the KEY, not on what was typed.**  ``E.T.``
        # is four characters and normalises to two, and the old count let it
        # through to a query that could not have found it anyway.
        if len(key) < theme.SUGGEST_MIN_CHARS or not words:
            return ()
        if not self._available:
            return ()
        if not self._has_search_names:
            # A library published before the index existed.  Worse, and not
            # nothing — see ``_has_search_names``.
            return self._suggest_by_substring(text, scope, limit)

        params = {"key": key, "limit": _sql_limit(limit)}
        # The name with the year (and a series' end year) on the end: what the
        # word tiers match, so a year can be one of the words.
        hay = ("(s.search_name || COALESCE(' ' || t.year, '')"
               " || COALESCE(' ' || t.end_year, ''))")
        gate, whole, prefix = [], [], []
        for n, word in enumerate(words):
            slot = "w%d" % n
            params[slot] = word
            # Padded on both sides, so "starts a word" is one pattern and does
            # not need a special case for the first word.
            whole.append("' ' || %s || ' ' LIKE '%% ' || :%s || ' %%'"
                         % (hay, slot))
            prefix.append("' ' || %s || ' ' LIKE '%% ' || :%s || '%%'"
                          % (hay, slot))
            gate.append("%s LIKE '%%' || :%s || '%%'" % (hay, slot))

        if scope is None:
            # **The seventh site ``_WHERE`` feeds, and the conditional one**
            # (§19.5).  With no scope this never calls ``_params`` at all, so
            # the Top 4 picker's suggestions are unscoped — deliberately, and
            # ``Hide → Logged`` does not reach them either.  Do not "fix" it:
            # §9.9 settles that Explore's flags scope its own bar and the
            # picker's are unscoped, because a favourite is not a browse.
            where = "1"
        else:
            where = _WHERE
            # ``self._q`` and not ``_params``: ``_WHERE`` names ``:genre`` and
            # ``:genre_added`` since 2026-08-25, and an unbound name raises
            # here into the ``except`` that makes ``_items`` return ``[]`` — a
            # search bar that silently never suggests anything.
            params.update(self._q(scope.option_scope()))

        # Built from ``SOURCE_ORDER`` rather than spelled out, so the vocabulary
        # and its ranking cannot drift apart — they are one list in one file.
        source_rank = ("CASE s.search_name_source "
                       + " ".join("WHEN '%s' THEN %d" % (name, n)
                                  for n, name in enumerate(SOURCE_ORDER))
                       + " ELSE %d END" % len(SOURCE_ORDER))
        tier = ("CASE WHEN s.search_name = :key THEN 0"
                "     WHEN s.search_name LIKE :key || ' %' THEN 1"
                "     WHEN s.search_name LIKE :key || '%' THEN 2"
                "     WHEN " + " AND ".join(whole) + " THEN 3"
                "     WHEN s.search_name LIKE '%' || :key || '%' THEN 4"
                "     WHEN " + " AND ".join(prefix) + " THEN 5"
                "     ELSE 6 END")
        # One number, so ``MIN`` can pick a title's best name in one pass.  The
        # tier is multiplied past the widest source rank can ever be, which is
        # what makes the tier dominant and the source a tiebreak rather than a
        # thumb on the scale.
        score = "((%s) * %d + (%s))" % (tier, len(SOURCE_ORDER) + 1, source_rank)

        # ``suggest_rank`` is an extra column ``_item_from_row`` never reads.
        # The GROUP BY is what makes a title with four names one row: a film
        # matched by both its title and an aka must not appear twice, and MIN
        # picks the better of the two rather than whichever SQLite met first.
        #
        # The WHERE gate is tier 6 spelled again, and it is not redundant: every
        # tier above it implies it — a query word that lies inside the key lies
        # inside one of its words, because normalised words hold no spaces — so
        # gating on the loosest tier throws away non-matches before the CASE
        # runs, and cannot throw away a match.
        sql = ("SELECT " + _ITEM_COLUMNS + """,
                    MIN(""" + score + """) AS suggest_rank
               FROM matched_title t
               JOIN matched_title_search_name s ON s.tconst = t.tconst
              WHERE (""" + where + """)
                AND (""" + " AND ".join(gate) + """)
              GROUP BY t.tconst
              ORDER BY suggest_rank, COALESCE(t.imdb_votes, 0) DESC,
                       t.sort_title
              LIMIT :limit""")
        return tuple(self._items(sql, params))

    def _suggest_by_substring(self, text: str, scope, limit: int) -> tuple:
        """What ``suggest_titles`` was before the index — the fallback path.

        Reached only by a library whose ``matched_title_search_name`` has never
        been built: an install running an old Match with a new app, or one where
        the boot step failed.  Kept whole rather than approximated, because the
        thing it has to do is behave exactly as this app did before, and a
        "close enough" fallback is a second search with its own bugs.
        """
        params = {"prefix": _like_pattern(text) + "%",
                  "anywhere": "%" + _like_pattern(text) + "%",
                  "limit": _sql_limit(limit)}
        if scope is None:
            where = "1"
        else:
            where = _WHERE
            params.update(self._q(scope.option_scope()))
        sql = ("SELECT " + _ITEM_COLUMNS + """,
                    CASE WHEN t.sort_title LIKE :prefix ESCAPE '\\' THEN 0
                         WHEN t.title_text LIKE :prefix ESCAPE '\\' THEN 1
                         ELSE 2 END AS suggest_rank
               FROM matched_title t
              WHERE (""" + where + """)
                AND (t.sort_title LIKE :anywhere ESCAPE '\\'
                  OR t.title_text LIKE :anywhere ESCAPE '\\'
                  OR CAST(t.year AS TEXT) LIKE :anywhere ESCAPE '\\')
              ORDER BY suggest_rank, COALESCE(t.imdb_votes, 0) DESC,
                       t.sort_title
              LIMIT :limit""")
        return tuple(self._items(sql, params))


# =========================================================== small helpers

def _sql_limit(limit) -> int:
    """``None`` is "every row", which SQLite spells ``LIMIT -1``."""
    return -1 if limit is None else max(0, int(limit))


def _like_pattern(text: str) -> str:
    """User text as a LIKE operand, with the wildcards taken out of it.

    Backslash first, or escaping ``%`` would then have its own escape escaped.

    **Only ``_suggest_by_substring`` calls this now**, and only on a library
    with no search index. The main path does not need it: ``normalise`` reduces
    its input to ``[a-z0-9 ]``, so the wildcards are gone before any pattern is
    built. Do not delete this as dead code — the fallback is the one path that
    matches against raw ``title_text``, where every character a person typed is
    still in play.

    **What this does not fix, and what no longer needs fixing.**  SQLite's
    ``LIKE`` folds case for ASCII only, so on this path ``éric`` will not find
    ``Éric`` — a limitation of the operator. That silent failure is exactly what
    the search index removes, by stripping the combining accent from both sides
    before either reaches SQL; it survives here only because a fallback that
    behaves differently from the app it is standing in for is worse than one
    that is merely worse.
    """
    for ch in ("\\", "%", "_"):
        text = text.replace(ch, "\\" + ch)
    return text


def genre_spec(genre: str) -> RailSpec:
    """The spec for a genre rail.  One place mints the key, so it is one shape."""
    return RailSpec(rail_key="genre:" + genre, rail_title=genre,
                    rail_kind="genre", rail_value=genre)


def decade_label(decade) -> str:
    """``1990`` → ``1990s``.  Display only; the stored value stays an integer."""
    return "%ds" % int(decade)


def decade_value(label: str) -> int | None:
    """``1990s`` → ``1990``.  The inverse, for reading a menu row back."""
    text = str(label).rstrip("s")
    return int(text) if text.isdigit() else None
