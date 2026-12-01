"""The Criter-Ian Collection — Explore's fixed last rail.  ``LAYOUT.md`` §9.14.

One hand-written list, and the one rail on Explore that is the household's
rather than the library's.  ``RailPool`` deals nine rows a week out of what
the library holds; this row is dealt by nobody, rotates never, and sits at
the bottom of every movie page whatever the filters say.

**Ids, not titles.**  The list is spelled ``(tconst, title, year)`` so a
person can read it, but only the ``tconst`` is ever queried.  A title-string
match would break on the next Tidy Names pass and would need the year rules
``match/`` already owns; an IMDb id survives rename, re-match and a rebuilt
``matched_data.db``.  The 2026-09-27 resolution against the live library
found 67 of the 69 owned — *Willy Wonka & the Chocolate Factory* (1971) and
*A Goofy Movie* (1995) are listed and not owned, and they draw nothing until
a copy is matched.  That is the rail being honest, not a defect to fix here.

**Its own module**, and not a constant in ``rail_pool.py``: ``rail_pool``
reads the library and is supposed to know nothing about a household, and
this list is exactly a household fact.  It imports ``RailSpec`` from
``library`` and nothing imports it but ``rail_pool``, so there is no cycle.

**Random order, and how.**  The ``collection`` kind's ORDER BY in
``library.RAIL_KINDS`` is a permutation of the IMDb numbers seeded from the
run's ``_rail_seed`` — a run-random odd multiplier plus the seed, modulo a
prime (the entry says why the multiplier has to vary too).  So the order is
new every run, the same across every rebuild in that run (a filter change
must not reshuffle the row under the cursor), and See all continues the same
order past the fortieth tile instead of dealing a second shuffle.  A
``random.shuffle`` here would do none of those three.
"""

from __future__ import annotations

from .library import RailSpec

#: What the head prints, and the one place the phrase lives.
COLLECTION_TITLE = "Criter-Ian Collection"

#: ``RailSpec.rail_key`` — stable, and shaped like the other keys
#: (``director:nm…``, ``decade:1980``) so a dict of rails cannot collide.
COLLECTION_KEY = "collection:criterian"

#: ``(tconst, title, year)``.  Order here is the list as Ian wrote it and
#: means nothing on screen — see the module docstring.
CRITERIAN_COLLECTION = (
    ("tt0076759", "Star Wars", 1977),
    ("tt1856101", "Blade Runner 2049", 2017),
    ("tt0084827", "Tron", 1982),
    ("tt5311514", "Your Name.", 2016),
    ("tt2278388", "The Grand Budapest Hotel", 2014),
    ("tt0120616", "The Mummy", 1999),
    ("tt0055614", "West Side Story", 1961),
    ("tt0117509", "Romeo + Juliet", 1996),
    ("tt0090728", "Big Trouble in Little China", 1986),
    ("tt0104652", "Porco Rosso", 1992),
    ("tt7775622", "Free Solo", 2018),
    ("tt1877830", "The Batman", 2022),
    ("tt1104001", "TRON: Legacy", 2010),
    ("tt0795421", "Mamma Mia!", 2008),
    ("tt4772188", "Flow", 2024),
    ("tt0816692", "Interstellar", 2014),
    ("tt0050083", "12 Angry Men", 1957),
    ("tt0075148", "Rocky", 1976),
    ("tt4633694", "Spider-Man: Into the Spider-Verse", 2018),
    ("tt0086567", "WarGames", 1983),
    ("tt0983193", "The Adventures of Tintin", 2011),
    ("tt2325989", "Teen Beach Movie", 2013),
    ("tt0423294", "Surf's Up", 2007),
    ("tt0373051", "Journey to the Center of the Earth", 2008),
    ("tt1677720", "Ready Player One", 2018),
    ("tt1485796", "The Greatest Showman", 2017),
    ("tt1706593", "Chronicle", 2012),
    ("tt1981677", "Pitch Perfect", 2012),
    ("tt0119217", "Good Will Hunting", 1997),
    ("tt0017136", "Metropolis", 1927),
    ("tt0432283", "Fantastic Mr. Fox", 2009),
    ("tt2911666", "John Wick", 2014),
    ("tt0082971", "Raiders of the Lost Ark", 1981),
    ("tt3531824", "Nerve", 2016),
    ("tt5104604", "Isle of Dogs", 2018),
    ("tt3783958", "La La Land", 2016),
    ("tt2066051", "Rocketman", 2019),
    ("tt1483797", "Redline", 2009),
    ("tt3262342", "Loving Vincent", 2017),
    ("tt0067992", "Willy Wonka & the Chocolate Factory", 1971),
    ("tt0079833", "The Castle of Cagliostro", 1979),
    ("tt0055928", "Dr. No", 1962),
    ("tt0166792", "Scooby-Doo on Zombie Island", 1998),
    ("tt0062512", "You Only Live Twice", 1967),
    ("tt0096061", "Scrooged", 1988),
    ("tt3666024", "The Red Turtle", 2016),
    ("tt0120382", "The Truman Show", 1998),
    ("tt1000095", "Pokémon Ranger and the Temple of the Sea", 2006),
    ("tt0240772", "Ocean's Eleven", 2001),
    ("tt3890160", "Baby Driver", 2017),
    ("tt2591814", "The Garden of Words", 2013),
    ("tt0047396", "Rear Window", 1954),
    ("tt2103281", "Dawn of the Planet of the Apes", 2014),
    ("tt1798188", "From Up on Poppy Hill", 2011),
    ("tt0113198", "A Goofy Movie", 1995),
    ("tt0082010", "An American Werewolf in London", 1981),
    ("tt0113799", "Memories", 1995),
    ("tt10366460", "CODA", 2021),
    ("tt0325980", "Pirates of the Caribbean: The Curse of the Black Pearl",
     2003),
    ("tt13651628", "Belle", 2021),
    ("tt0756683", "The Man from Earth", 2007),
    ("tt0054698", "Breakfast at Tiffany's", 1961),
    ("tt0129167", "The Iron Giant", 1999),
    ("tt0060196", "The Good, the Bad and the Ugly", 1966),
    ("tt6225520", "The Man Who Invented Christmas", 2017),
    ("tt0076929", "Wizards", 1977),
    ("tt0054038", "The Lost World", 1960),
    ("tt0052948", "Journey to the Center of the Earth", 1959),
    ("tt0123755", "Cube", 1997),
)

assert len({t for t, _, _ in CRITERIAN_COLLECTION}) == len(CRITERIAN_COLLECTION)


def collection_ids() -> tuple:
    """Every id on the list, owned or not.  The library decides which draw."""
    return tuple(t for t, _, _ in CRITERIAN_COLLECTION)


def collection_spec() -> RailSpec:
    """The spec ``RailPool.edition`` appends last on every movie page.

    A function rather than a module constant so the list is read when the
    page is built — which is what lets a test swap the list for fixture ids
    and drive the rail through the real page.

    ``floored=False``: §9.13's six-title floor is for rails the page offers
    unprompted, and this one was asked for by name.  An **empty** one is
    still dropped — ``ExplorePage.apply_filters`` says why.
    """
    return RailSpec(COLLECTION_KEY, COLLECTION_TITLE, "collection",
                    rank_ids=collection_ids(), floored=False)
