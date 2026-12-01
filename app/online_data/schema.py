"""The shape of ``online_data.db``.  SQL lives here as strings, not as a
``.sql`` file, so the pipeline has no data file to locate at runtime -- one
less thing to get wrong when the app is launched from an arbitrary folder or
eventually frozen into an executable.

Three layers, and the split matters:

    RAW      one table per IMDb file, per Wikidata query group.  Column names
             mirror the source.  Nothing is interpreted here, so a bad guess
             about the data can be fixed without re-downloading anything.
    DERIVED  title_genre -- facts computed from RAW by a set-based
             INSERT..SELECT at assemble time.
    READ     `media` -- one wide row per title, which is the only table the
             Explore page ever needs to touch.

This file is **dataset A, the catalogue** (LAYOUT.md §10.2): titles that
exist in the world, independent of what the user owns.  It says nothing
about files on disk, and it must stay that way -- the local index and the
matches between the two are separate stores with separate recovery stories,
and re-downloading this file must not invalidate either.

`media` is a real table and not a view on purpose.  A view would re-run a
six-way join on every keystroke in the Filter dropdown; the table costs a
few hundred megabytes once and turns those queries into a single indexed
scan.  Episodes are deliberately left out of it -- they are roughly eight of
IMDb's twelve million titles and the app shows series, not episodes.  They
remain reachable through ``title_episode``.

Indices are created *after* the bulk load, never before: maintaining a
B-tree while inserting 90 million rows costs more than building it once at
the end, by a wide margin.
"""

from __future__ import annotations

# ============================================================ pragmas
# Applied to the *build* database only.  They trade crash-safety for speed,
# which is exactly the right trade here: the build database is disposable, and
# a crash means re-running the step rather than losing user data.  The live
# file is only ever produced by an atomic rename of a finished build.
BUILD_PRAGMAS = (
    "PRAGMA journal_mode = OFF",
    "PRAGMA synchronous = OFF",
    "PRAGMA temp_store = MEMORY",
    "PRAGMA cache_size = -262144",   # 256 MB, negative == kibibytes
    "PRAGMA locking_mode = EXCLUSIVE",
)

# Applied to the finished file before it is published.  WAL so the app can
# read while a future run writes, and one full ANALYZE so the query planner
# has statistics for the Explore filters.
PUBLISH_PRAGMAS = (
    "PRAGMA journal_mode = WAL",
    "PRAGMA synchronous = NORMAL",
    "ANALYZE",
)

# ============================================================ raw: IMDb
# Column names are IMDb's, snake_cased.  '\N' in the source becomes SQL NULL
# at parse time, so nothing downstream has to know about that sentinel.

IMDB_SQL = """
CREATE TABLE IF NOT EXISTS title (
    tconst           TEXT PRIMARY KEY,
    title_type       TEXT,
    primary_title    TEXT,
    original_title   TEXT,
    is_adult         INTEGER,
    start_year       INTEGER,
    end_year         INTEGER,
    runtime_minutes  INTEGER,
    genres           TEXT
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS title_akas (
    tconst             TEXT,
    ordering           INTEGER,
    title              TEXT,
    region             TEXT,
    language           TEXT,
    types              TEXT,
    attributes         TEXT,
    is_original_title  INTEGER
);

CREATE TABLE IF NOT EXISTS title_crew (
    tconst     TEXT PRIMARY KEY,
    directors  TEXT,
    writers    TEXT
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS title_episode (
    tconst          TEXT PRIMARY KEY,
    parent_tconst   TEXT,
    season_number   INTEGER,
    episode_number  INTEGER
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS title_principals (
    tconst      TEXT,
    ordering    INTEGER,
    nconst      TEXT,
    category    TEXT,
    job         TEXT,
    characters  TEXT
);

CREATE TABLE IF NOT EXISTS title_ratings (
    tconst          TEXT PRIMARY KEY,
    average_rating  REAL,
    num_votes       INTEGER
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS name (
    nconst              TEXT PRIMARY KEY,
    primary_name        TEXT,
    birth_year          INTEGER,
    death_year          INTEGER,
    primary_professions TEXT,
    known_for_titles    TEXT
) WITHOUT ROWID;
"""

# ============================================================ raw: Wikidata
# Keyed by QID, with the IMDb id carried on wd_item so every join back to the
# IMDb side is a single equality on tconst.
#
# The multi-valued relations are separate narrow tables rather than columns on
# wd_item, because a film has three genres and two countries and squeezing
# them into one row means either a delimiter (unsearchable) or a cross-product
# in the SPARQL result (which is what makes those queries explode).

WIKIDATA_SQL = """
CREATE TABLE IF NOT EXISTS wd_item (
    qid              TEXT PRIMARY KEY,
    tconst           TEXT,
    label            TEXT,
    description      TEXT,
    publication_date TEXT,
    duration_minutes REAL,
    image_url        TEXT,
    wikipedia_url    TEXT
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS wd_genre (
    qid        TEXT,
    value_qid  TEXT,
    label      TEXT,
    PRIMARY KEY (qid, value_qid)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS wd_country (
    qid        TEXT,
    value_qid  TEXT,
    label      TEXT,
    PRIMARY KEY (qid, value_qid)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS wd_language (
    qid        TEXT,
    value_qid  TEXT,
    label      TEXT,
    PRIMARY KEY (qid, value_qid)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS wd_type (
    qid        TEXT,
    value_qid  TEXT,
    label      TEXT,
    PRIMARY KEY (qid, value_qid)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS wd_external_id (
    qid     TEXT,
    source  TEXT,
    value   TEXT,
    PRIMARY KEY (qid, source, value)
) WITHOUT ROWID;
"""

# ============================================================ meta
# Build provenance.  Not decoration: `library.py` needs to know which build it
# is reading, and a support question about a wrong-looking film is answered by
# the source timestamps in here.

META_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key    TEXT PRIMARY KEY,
    value  TEXT
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS source_file (
    source        TEXT,
    name          TEXT,
    url           TEXT,
    bytes         INTEGER,
    etag          TEXT,
    last_modified TEXT,
    fetched_at    TEXT,
    rows          INTEGER,
    PRIMARY KEY (source, name)
) WITHOUT ROWID;
"""

# ============================================================ derived + read
#
# `title_genre` explodes IMDb's comma-joined `genres` column.  LAYOUT.md §9.7
# makes genre structural -- it decides how many rows the Explore page has --
# so it cannot stay a string that every query has to LIKE against.
#
# `media.category` answers §9.2's Live Action / Animated / Anime dropdown.
# Nothing publishes that field, so it is inferred, and the rule is written
# down here because it is a judgement call rather than a fact:
#     anime     = animated AND Wikidata says country of origin is Japan (Q17)
#     animated  = IMDb genres contain Animation
#     otherwise live action
#
# **There is deliberately no `is_4k` column.**  §9.3 wants a Non-4K hide
# toggle, but resolution is a property of the user's own copy of a file, not
# of a title, so it belongs to the local index (LAYOUT.md §10.2 dataset B)
# and reaches an Explore tile through the match, not through this table.  An
# always-zero column here would look like an answer and would be read as one.
#
# `wd_primary_item` is the one Wikidata item chosen to represent each IMDb
# title id.  **It exists because `wd_item.tconst` is not unique and never can
# be.**  Wikidata models a series, each of its seasons, and each expansion of
# a game as separate items, and every one of them may carry the same P345 --
# `tt2171359` has nineteen, one per year of a Brazilian TV special.  IMDb has
# a single title there, so joining `title` to `wd_item` on `tconst` fans one
# title into nineteen rows and `media.id` collides.  See `assemble` for the
# rule that picks the survivor and for why the UNIQUE index below is the
# point of the table rather than an optimisation.

DERIVED_SQL = """
CREATE TABLE IF NOT EXISTS title_genre (
    tconst  TEXT,
    genre   TEXT,
    PRIMARY KEY (tconst, genre)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS wd_primary_item (
    tconst           TEXT PRIMARY KEY,
    qid              TEXT NOT NULL,
    label            TEXT,
    description      TEXT,
    publication_date TEXT,
    duration_minutes REAL,
    image_url        TEXT,
    wikipedia_url    TEXT
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS media (
    id          TEXT PRIMARY KEY,   -- tconst; the app's MediaRef.media_id
    kind        TEXT,               -- 'movie' | 'tv'
    title_type  TEXT,               -- IMDb's finer classification, kept
    title       TEXT,
    original_title TEXT,
    year        INTEGER,
    end_year    INTEGER,
    runtime     INTEGER,
    adult       INTEGER,
    genres      TEXT,
    category    TEXT,               -- TV only: live_action | animated | anime
    country     TEXT,
    language    TEXT,
    rating      REAL,
    votes       INTEGER,
    artwork     TEXT,               -- Wikidata P18 image URL, or NULL
    overview    TEXT,               -- Wikidata description
    wikipedia   TEXT,
    qid         TEXT
) WITHOUT ROWID;
"""

#: IMDb ``titleType`` values that become rows in ``media``, and what they
#: become.  ``tvEpisode`` is absent on purpose -- see the module docstring.
MEDIA_KINDS = {
    "movie": "movie",
    "tvMovie": "movie",
    "video": "movie",
    "short": "movie",
    "tvShort": "movie",
    "tvSeries": "tv",
    "tvMiniSeries": "tv",
    "tvSpecial": "tv",
}

#: Wikidata QID for Japan, used by the anime rule above.
QID_JAPAN = "Q17"

# ============================================================ indices
# Created only after every bulk insert has finished.

INDEX_SQL = """
CREATE INDEX IF NOT EXISTS ix_title_type      ON title (title_type);
CREATE INDEX IF NOT EXISTS ix_akas_tconst     ON title_akas (tconst);
CREATE INDEX IF NOT EXISTS ix_episode_parent  ON title_episode (parent_tconst);
CREATE INDEX IF NOT EXISTS ix_principals_t    ON title_principals (tconst);
CREATE INDEX IF NOT EXISTS ix_principals_n    ON title_principals (nconst);
CREATE INDEX IF NOT EXISTS ix_wd_item_tconst  ON wd_item (tconst);
CREATE INDEX IF NOT EXISTS ix_title_genre_g   ON title_genre (genre);

CREATE INDEX IF NOT EXISTS ix_media_kind      ON media (kind, year);
CREATE INDEX IF NOT EXISTS ix_media_year      ON media (year);
CREATE INDEX IF NOT EXISTS ix_media_country   ON media (country);
CREATE INDEX IF NOT EXISTS ix_media_language  ON media (language);
CREATE INDEX IF NOT EXISTS ix_media_category  ON media (category);
CREATE INDEX IF NOT EXISTS ix_media_votes     ON media (votes DESC);
"""

# ============================================================ views
# The two "media data files" of LAYOUT.md §10.2, which turned out not to need
# to be files at all.  The Explore source toggle selects a view name.

VIEW_SQL = """
CREATE VIEW IF NOT EXISTS movies AS SELECT * FROM media WHERE kind = 'movie';
CREATE VIEW IF NOT EXISTS tv     AS SELECT * FROM media WHERE kind = 'tv';
"""


def all_schema() -> str:
    """Every CREATE TABLE, in dependency order.  Safe to run repeatedly."""
    return IMDB_SQL + WIKIDATA_SQL + META_SQL + DERIVED_SQL
