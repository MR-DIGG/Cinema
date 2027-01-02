"""The SQL for both files this package owns.  Strings, not ``.sql`` files, so
there is no data file to locate at runtime -- one less thing to get wrong when
the app is launched from an arbitrary folder or eventually frozen.

Two databases, and the split is the whole design:

    local_data.db     What is on disk.  Scan and Probe write DIFFERENT COLUMNS
                      OF THE SAME ROW, because a probe result is an attribute
                      of a scanned file rather than a separate record.
                      Reconciled IN PLACE, never republished -- the probe data
                      is the expensive thing and a temp-file swap would throw
                      away the incrementality that makes a rescan cheap.

    matched_data.db   The library.  One row per owned title, rebuilt whole by
                      every Match and published with an atomic rename.

`matched_data.db` snapshots the catalogue fields the UI reads instead of
holding a bare ``(file_id, tconst)`` mapping.  A bare mapping would force every
tile render to open the multi-gigabyte catalogue; a snapshot means Home and
Explore query a few thousand rows.  ``matched_title.tconst`` is the IMDb id, so
re-joining to live catalogue data is never blocked, and ``matched_meta``
records which catalogue build the snapshot came from.


NAMING RULES -- READ BEFORE ADDING A COLUMN
===========================================

**Every table name is prefixed with the database that owns it**: ``local_``,
``matched_``, ``mindex_``.  This is not tidiness, it is a correctness rule.
``online_data.db`` already defines ``title``, ``title_genre``, ``title_akas``,
``media`` and ``meta``.  The read layer ``ATTACH``es the catalogue and the
library into one connection, and **SQLite resolves an unqualified table name by
searching the databases in order and silently taking the first hit.**  A
``matched_data.db`` table called ``title`` would mean ``SELECT ... FROM title``
returns IMDb's raw table on one code path and the library on another, with no
error either time.  Prefixes make that impossible to write.

Three more rules, for the same reason at column level:

* **No bare ``id``.**  Primary keys are ``file_id``, ``root_id``, ``tconst`` --
  so a join condition reads correctly with no table qualifier in sight.
* **A word that means two things gets its context back.**  ``kind`` is
  ``media_kind`` (movie/tv) in the library and ``stream_type``
  (video/audio/subtitle) in the local index; those are different questions and
  must not share a name.  Likewise ``status`` is ``presence`` on a file and
  ``reachability`` on a root.
* **Units live in the name** wherever there could be doubt: ``size_bytes``,
  ``duration_s``, ``runtime_min``, ``mtime_ns``.

Nothing in this file may rename anything in ``online_data.db``.  That is a
separate, working system; the prefixes here are what keep the two apart.
"""

from __future__ import annotations

SCHEMA_VERSION = 1

# ============================================================ pragmas
# local_data.db is written incrementally and must survive a crash mid-run, so
# it gets WAL rather than the catalogue build's journal_mode=OFF.  There is no
# "re-run from scratch" story here -- the file IS the accumulated work.
LOCAL_PRAGMAS = (
    "PRAGMA journal_mode = WAL",
    "PRAGMA synchronous = NORMAL",
    "PRAGMA temp_store = MEMORY",
)

# The Match build database is disposable: a crash means re-running Match, which
# costs minutes and loses nothing.  So it gets the fast, unsafe pragmas.
BUILD_PRAGMAS = (
    "PRAGMA journal_mode = OFF",
    "PRAGMA synchronous = OFF",
    "PRAGMA temp_store = MEMORY",
    "PRAGMA cache_size = -65536",     # 64 MB, negative == kibibytes
)

PUBLISH_PRAGMAS = (
    "PRAGMA journal_mode = WAL",
    "PRAGMA synchronous = NORMAL",
    "ANALYZE",
)


# ============================================================ local_data.db
#
# Identity is `local_file.file_id`, a surrogate integer, and NOT the path.  Two
# rules ride on that, both protecting the expensive stages from the cheap one:
#
#   * `rel_path` is relative to a configured root, so re-pointing a root after
#     a drive letter changes reconnects every file underneath it with its probe
#     row and its match intact.  An absolute path would make D:->E: look like a
#     library-wide deletion.
#   * matched_data.db references `file_id`, so reorganising folders cannot
#     break a match.
#
# `seen_epoch` drives the sweep.  Rows are marked missing only for roots that
# were walked to completion, so an unplugged drive is skipped rather than
# emptied, and an interrupted scan marks nothing at all.

LOCAL_SQL = """
CREATE TABLE IF NOT EXISTS local_meta (
    meta_key    TEXT PRIMARY KEY,
    meta_value  TEXT
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS local_root (
    root_id         TEXT PRIMARY KEY,
    root_path       TEXT,
    root_label      TEXT,
    reachability    TEXT,        -- ok | unreachable | removed (2026-09-25)
    last_walked_at  TEXT,
    last_epoch      INTEGER
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS local_file (
    file_id           INTEGER PRIMARY KEY,
    root_id           TEXT NOT NULL,
    rel_path          TEXT NOT NULL,
    file_name         TEXT,
    file_ext          TEXT,
    size_bytes        INTEGER,
    mtime_ns          INTEGER,

    presence          TEXT DEFAULT 'present',   -- present | missing
    first_seen_epoch  INTEGER,
    seen_epoch        INTEGER,
    missing_since     TEXT,

    -- Probe's columns.  probe_status NULL means "never probed", which is a
    -- different thing from 'failed' and must stay distinguishable.
    probe_status      TEXT,      -- NULL | ok | failed | timeout | unreadable
    probe_signature   TEXT,      -- "size_bytes:mtime_ns" at probe time
    probed_at         TEXT,
    probe_error       TEXT,

    duration_s        REAL,
    container         TEXT,
    bitrate_bps       INTEGER,
    video_codec       TEXT,
    width             INTEGER,
    height            INTEGER,
    fps               REAL,
    bit_depth         INTEGER,
    hdr_format        TEXT,
    audio_count       INTEGER,
    audio_langs       TEXT,
    subtitle_count    INTEGER,
    subtitle_langs    TEXT,
    resolution_class  TEXT,      -- sd | 720p | 1080p | 4k

    UNIQUE (root_id, rel_path)
);

CREATE TABLE IF NOT EXISTS local_stream (
    file_id      INTEGER NOT NULL,
    stream_idx   INTEGER NOT NULL,
    stream_type  TEXT,            -- video | audio | subtitle | other
    codec        TEXT,
    lang         TEXT,
    stream_title TEXT,
    channels     INTEGER,
    width        INTEGER,
    height       INTEGER,
    is_default   INTEGER,
    is_forced    INTEGER,
    PRIMARY KEY (file_id, stream_idx)
) WITHOUT ROWID;

-- ffprobe's whole JSON, zlib'd.  About 1-2 KB a file, so tens of megabytes on
-- a large library -- and it means every future question about a file ("is this
-- Dolby Vision?", "how many chapters?") is answered by re-parsing local data
-- instead of re-walking the disk.
CREATE TABLE IF NOT EXISTS local_probe_raw (
    file_id     INTEGER PRIMARY KEY,
    ffprobe_json_z  BLOB
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS local_scan_run (
    epoch          INTEGER PRIMARY KEY,
    started_at     TEXT,
    finished_at    TEXT,
    roots_walked   INTEGER,
    files_found    INTEGER,
    files_added    INTEGER,
    files_changed  INTEGER,
    files_moved    INTEGER,
    files_missing  INTEGER,
    files_skipped  INTEGER,
    run_status     TEXT           -- ok | cancelled | failed
);

-- Window 9's record of what it renamed.  USER DATA in the sense that matters:
-- it is the only thing standing between a person and six hundred filenames
-- they cannot get back.  `local_data.db` is reconciled in place and never
-- republished, so unlike matched_data.db's user tables this needs no carry.
CREATE TABLE IF NOT EXISTS local_rename (
    rename_id     INTEGER PRIMARY KEY,
    batch_id      TEXT NOT NULL,   -- one per press of Rename
    file_id       INTEGER NOT NULL,
    root_id       TEXT NOT NULL,
    old_rel_path  TEXT NOT NULL,
    new_rel_path  TEXT NOT NULL,
    renamed_at    TEXT,
    undone_at     TEXT             -- NULL until Undo puts it back
);

-- A name the person looked at and chose to keep.  Without this a row they
-- deliberately refused comes back every time the window opens, and the one
-- that matters is a note somebody left themselves inside a filename.
--
-- `kept_name` is the name AT THE TIME OF REFUSAL, not a flag: rename the file
-- by hand afterwards and the refusal lapses, because it was about that name
-- and that name is gone.
CREATE TABLE IF NOT EXISTS local_name_keep (
    file_id     INTEGER PRIMARY KEY,
    kept_name   TEXT,
    created_at  TEXT
) WITHOUT ROWID;

-- A folder Tidy Names created or renamed (§23b).  Its own table rather than
-- rows in `local_rename` because a folder has no file_id and that column is
-- NOT NULL there, and because undo walks the two in a fixed order: files
-- back first, then folders, then created folders removed -- and only when
-- empty, never recursively.  `change_kind` is `create` (old_rel_path NULL) or
-- `rename`.
CREATE TABLE IF NOT EXISTS local_folder_change (
    change_id     INTEGER PRIMARY KEY,
    batch_id      TEXT NOT NULL,
    root_id       TEXT NOT NULL,
    change_kind   TEXT NOT NULL,
    old_rel_path  TEXT,
    new_rel_path  TEXT NOT NULL,
    changed_at    TEXT,
    undone_at     TEXT
);
"""

#: Columns `local_rename` gained after libraries already held rows, added by
#: `ensure_columns` on the way in (§23b).  `new_root_id`: a film leaving a
#: series folder for the film archive changes root, and a rename that cannot
#: say so cannot be undone.  NULL means "same root", which every film-mode
#: rename is.  `rename_kind`: NULL for a rename or a move; `remove` for a
#: source that yielded to an identical copy already in the film archive, whose
#: `new_rel_path` is then the copy's path, so undo can copy it back.
LOCAL_RENAME_COLUMNS = {"new_root_id": "TEXT", "rename_kind": "TEXT"}

LOCAL_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS ix_local_rename_batch ON local_rename (batch_id);
CREATE INDEX IF NOT EXISTS ix_local_folder_change_batch ON local_folder_change (batch_id);
CREATE INDEX IF NOT EXISTS ix_local_file_presence ON local_file (presence);
CREATE INDEX IF NOT EXISTS ix_local_file_probe    ON local_file (probe_status);
CREATE INDEX IF NOT EXISTS ix_local_file_sig      ON local_file (size_bytes, mtime_ns);
CREATE INDEX IF NOT EXISTS ix_local_file_root     ON local_file (root_id, seen_epoch);
"""


# ============================================================ matched_data.db
#
# `decade` is stored rather than computed.  It is the one derived column that
# earns its keep: it makes the Year filter an indexed equality instead of a
# range scan, makes the option list a plain SELECT DISTINCT, and removes the
# "sort chronologically, not alphabetically" trap by making the values ints.
#
# `sort_title` is the ORDER BY column -- leading article stripped, once, here,
# rather than in every query.
#
# Genre, country and language are EXPLODED into their own tables.  The
# catalogue collapses country and language to a single arbitrary value (its
# subquery orders by `value_qid`, which sorts as a string, so Q1000 < Q142 <
# Q30 -- a coin flip).  A film has more than one country; filtering on the
# collapsed column silently drops co-productions.  The full sets live in the
# catalogue's wd_country / wd_language tables and are read from there.
#
# `matched_pin`, `matched_user_title` and `matched_title.added_at` are carried
# forward across every rebuild.  The first two are user data.  `added_at` is the
# one that will be forgotten, because it looks derived -- but recomputing it
# makes the entire library newly-added on every Match run.

#: The three tables a PERSON fills in.  Split out of ``MATCHED_SQL`` because
#: two places create them: the Match build, and ``app/match_decisions.py``,
#: which has to be able to record a decision against a library published
#: before the table existed.  One text, so the two cannot drift.
MATCHED_USER_SQL = """
-- USER DATA.  Copied forward into every rebuild, never recomputed.
CREATE TABLE IF NOT EXISTS matched_pin (
    pin_scope   TEXT NOT NULL,   -- file | folder
    pin_key     TEXT NOT NULL,   -- file_id as text, or "<root_id>/<folder>".
                                 -- The root id is IN the folder key because a
                                 -- root-relative path is not unique across
                                 -- roots: E:\Film Archive and K:\TV Archive can
                                 -- both hold a "Grimm · 2011", and a pin that
                                 -- matched both would place one root's files on
                                 -- the other root's title.  Built by
                                 -- match.write.folder_pin_key -- one spelling.
    tconst      TEXT,
    -- Which season of `tconst` this folder is, or NULL for "the filename
    -- already knows".  **It overrides the season and never the episode.**
    -- `Haikyuu!! To The Top · 2020 - S01E07.mkv` contributes its 7; the 1 is
    -- discarded and replaced by this.  Only meaningful when
    -- `pin_scope = 'folder'`: a season is a property of a folder of episodes,
    -- and a single file pinned on its own already carries its own season.
    --
    -- It exists because a pin could previously say only WHICH SERIES, and
    -- IMDb files whole sub-series as seasons of a parent -- *Alicization* is
    -- Sword Art Online season 3, *To The Top* is Haikyuu!! season 4.  Pinning
    -- those to the parent without this lands every one of them on season 1,
    -- on top of the real season 1.
    pin_season  INTEGER,
    pin_note    TEXT,
    created_at  TEXT,
    PRIMARY KEY (pin_scope, pin_key)
) WITHOUT ROWID;

-- USER DATA.  Files a person looked at in Window 8 and said are not a title:
-- featurettes, gag reels, behind-the-scenes clips.  A dismissal is NOT a pin
-- with a null tconst -- `load_pins` already filters `tconst IS NOT NULL`, so a
-- null there would be silently inert, and it would make one column mean both
-- "no answer yet" and "there is no answer".  Same (scope, key) shape as
-- `matched_pin` on purpose: the two tables are read together and a person
-- decides both in the same window, so one key spelling serves both.
CREATE TABLE IF NOT EXISTS matched_dismissal (
    dismiss_scope  TEXT NOT NULL,   -- file | folder
    dismiss_key    TEXT NOT NULL,   -- file_id as text, or "<root_id>/<folder>"
    dismiss_note   TEXT,
    created_at     TEXT,
    PRIMARY KEY (dismiss_scope, dismiss_key)
) WITHOUT ROWID;

-- USER DATA.  Titles the user named by hand for files the catalogue does not
-- contain.  Not yet minted by Match -- the table exists so the deferred
-- feature is additive rather than a schema change.
CREATE TABLE IF NOT EXISTS matched_user_title (
    user_title_id  TEXT PRIMARY KEY,
    title_text     TEXT,
    year           INTEGER,
    media_kind     TEXT,
    created_at     TEXT
) WITHOUT ROWID;
"""


#: The normalised names search matches against -- LAYOUT.md 9.9.
#:
#: **Why a table of names and not a column on `matched_title`.**  A title has
#: more than one name.  `Rashomon` is stored as `Rashomon` with a circumflex,
#: `The Passion of Joan of Arc` is released as `La passion de Jeanne d'Arc`,
#: and a person typing either means the same film.  A single derived column
#: could hold one of those, so it would have to pick, and picking is the bug.
#:
#: **`search_name`, never `name`, and that is the ATTACH rule again.**
#: `online_data.db` has a table called `name` and it holds PEOPLE.  These two
#: files are ATTACHed together by `match_decisions` and by the Match build, so
#: a column called `name` or `name_source` here would sit in the same namespace
#: as the person table and read as a person's name to anybody skimming a query.
#: 16.7 exists for exactly this, and the resolution would be silent.
#:
#: **`search_name_source` ranks a match, it does not merely label it.**  An aka
#: is a real name for the film but a less likely one for a person to type, and
#: some of them are junk working titles -- IMDb lists *Waif* for `The Kid`.  So
#: the source is read back as a tiebreak and an alias can never outrank a
#: primary title, which is the same posture `match_index.db` takes with
#: `match_weight` and for the same reason.
#:
#: Created by `CREATE TABLE IF NOT EXISTS` and populated additively, so a
#: library published before this feature gains search without a Match re-run --
#: the precedent `match_decisions._open_write` set.
MATCHED_SEARCH_SQL = """
CREATE TABLE IF NOT EXISTS matched_title_search_name (
    tconst             TEXT NOT NULL,
    search_name        TEXT NOT NULL,   -- match.parse.normalise of one name
    search_name_source TEXT NOT NULL,   -- primary | original | aka
    PRIMARY KEY (tconst, search_name)
) WITHOUT ROWID;
"""


MATCHED_SEARCH_INDEX_SQL = """
-- By SEARCH_NAME, the opposite direction from the primary key, for the same
-- reason ix_matched_genre exists: every query asks "which titles are called
-- something like this", never "what is this title called".
CREATE INDEX IF NOT EXISTS ix_matched_search_name
    ON matched_title_search_name (search_name);
"""


MATCHED_SQL = """
CREATE TABLE IF NOT EXISTS matched_meta (
    meta_key    TEXT PRIMARY KEY,
    meta_value  TEXT
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS matched_title (
    tconst              TEXT PRIMARY KEY,   -- the catalogue's IMDb id
    media_kind          TEXT,               -- movie | tv
    title_text          TEXT,
    original_title_text TEXT,
    sort_title          TEXT,
    year                INTEGER,
    decade              INTEGER,
    end_year            INTEGER,
    runtime_min         INTEGER,
    tv_category         TEXT,               -- tv only: live_action|animated|anime
    is_adult            INTEGER,
    imdb_rating         REAL,
    imdb_votes          INTEGER,
    artwork_url         TEXT,
    overview_text       TEXT,
    wikidata_qid        TEXT,

    copy_count          INTEGER DEFAULT 0,
    episode_count       INTEGER DEFAULT 0,
    season_count        INTEGER DEFAULT 0,
    best_width          INTEGER,
    best_resolution_class TEXT,
    has_4k_copy         INTEGER DEFAULT 0,
    has_hdr_copy        INTEGER DEFAULT 0,
    total_bytes         INTEGER DEFAULT 0,

    added_at            TEXT,
    match_confidence    REAL,
    match_method        TEXT                -- exact | scored | second_look | pinned
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS matched_title_genre (
    tconst  TEXT NOT NULL,
    genre   TEXT NOT NULL,
    PRIMARY KEY (tconst, genre)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS matched_title_country (
    tconst   TEXT NOT NULL,
    country  TEXT NOT NULL,
    PRIMARY KEY (tconst, country)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS matched_title_language (
    tconst    TEXT NOT NULL,
    language  TEXT NOT NULL,
    PRIMARY KEY (tconst, language)
) WITHOUT ROWID;

-- The people the highlight band's credits column shows, and the person popup
-- reads back the other way (LAYOUT.md §9.7, §9.11).
--
-- **`person_role`, never `category`, and that is correctness rather than
-- style.**  IMDb calls this column `category` in `title_principals`, and
-- `matched_title.tv_category` already means the TV subcategory —
-- `live_action | animated | anime`.  Two `category` columns holding unrelated
-- vocabularies in files that get ATTACHed together is the collision §16.7
-- exists to prevent, and this one would resolve SILENTLY: it hands actors to a
-- filter that asked for `anime`.
--
-- **There is no `media_person` beside this.**  §10.2's first draft had one — a
-- derived table in `online_data.db`, built by `assemble.py` alongside
-- `title_genre`.  It was dropped 2026-08-24 because it would have been a
-- verbatim copy of `title_principals`: that table is ALREADY one row per
-- person and already carries `ix_principals_t`.  `title_genre` exists only
-- because IMDb's `genres` is a comma-joined string that has to be exploded;
-- principals need no explosion.  The copy would have cost ~25–30M rows in an
-- 18 GB file for no information gain, so Match reads the raw table directly
-- and renames on the way in.
--
-- **Ten snapshotted, four shown.**  Ten is IMDb's own cap on
-- `title_principals`, so taking all of them costs nothing and means a later
-- change to the ordering rule never has to reopen the catalogue.
--
-- `person_name` is denormalised out of the catalogue's `name` table, like every
-- other column Match snapshots: the band must never open `online_data.db`.
CREATE TABLE IF NOT EXISTS matched_title_person (
    tconst           TEXT NOT NULL,
    person_ordering  INTEGER NOT NULL,   -- IMDb's billing order
    nconst           TEXT NOT NULL,
    person_name      TEXT,
    person_role      TEXT,               -- director | writer | actor | actress | …
    person_character TEXT,               -- IMDb's `characters`, FIRST entry only
    PRIMARY KEY (tconst, person_ordering)
) WITHOUT ROWID;

-- Wikidata P136, cleaned, and the ONLY vocabulary Explore's rails 2 and 4 are
-- made from (LAYOUT.md §9.13, build item 28).
--
-- **`wikigenre`, never `tag` and never `genre`.**  Three lists of genres are
-- now in play — IMDb's 24 in `matched_title_genre`, these ~115, and the
-- household's own claims in `user_tag.db`'s `tag_def` / `tag_claim` — and each
-- has a different job.  §16.7's rule is that one list of genres must never be
-- confusable with another list of genres, and this is the case it was written
-- for.  `matched_title_genre` stays IMDb's and only IMDb's.
--
-- Two tables and not one: the join table answers "which labels does this title
-- carry", and the vocabulary table answers "what KIND of label is this" —
-- which is a fact about the whole owned library and would otherwise be
-- recomputed on every page build.
--
-- **The join table is NOT floored and the vocabulary table is.**  §9.13's six
-- is geometry, and it describes an *unrequested* rail on the unfiltered page.
-- Once a genre is chosen the page intersects, and a label with four owned
-- titles overall can have six inside Thriller — so applying the floor here
-- would silently shrink every genre page.
CREATE TABLE IF NOT EXISTS matched_title_wikigenre (
    tconst      TEXT NOT NULL,
    wikigenre   TEXT NOT NULL,
    PRIMARY KEY (tconst, wikigenre)
) WITHOUT ROWID;

-- `containment_pct` is the share of this label's owned titles that also carry
-- `parent_genre`, and §9.13 splits the vocabulary on it at 70%: at or above is
-- a CHILD (`slasher` is 97% Horror) and below is a THEME (`ghost film` is 49%
-- Horror).  Row 4 deals from the children and row 2 from the themes, so the
-- page always offers one of each.
--
-- **The split decides only what the UNFILTERED page shows**, and that is the
-- sentence this comment exists for.  Once a genre has been chosen, containment
-- is irrelevant — nobody cares that `slasher` belongs to Horror when there are
-- fifty-two slashers among the thrillers.
CREATE TABLE IF NOT EXISTS matched_wikigenre (
    wikigenre       TEXT PRIMARY KEY,
    parent_genre    TEXT,       -- the commonest IMDb genre among its titles
    containment_pct REAL,       -- >= 70 is a child, < 70 is a theme
    title_count     INTEGER     -- owned titles carrying it, before any filter
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS matched_title_file (
    tconst          TEXT NOT NULL,
    file_id         INTEGER NOT NULL,
    file_role       TEXT,        -- main | extra | sample | episode
    season_number   INTEGER,
    episode_number  INTEGER,
    part_number     INTEGER,
    episode_tconst  TEXT,
    episode_title   TEXT,        -- §9.7's picker: the episode's own name, from
                                 -- the catalogue's raw `title`, which keeps
                                 -- tvEpisode rows even though `media` drops them
    PRIMARY KEY (tconst, file_id)
) WITHOUT ROWID;

-- Files Match refused to place.  Named for what happened to them, not for the
-- absence of a match, so it reads correctly beside the tables above.
CREATE TABLE IF NOT EXISTS matched_unresolved_file (
    file_id         INTEGER PRIMARY KEY,
    guess_title     TEXT,
    guess_year      INTEGER,
    guess_kind      TEXT,   -- "tv" when the parser saw evidence; NULL means
                            -- the parser stated no kind, not data lost
    reject_reason   TEXT,   -- unparsed | no_candidate | below_score | below_margin
    best_score      REAL,
    candidates_json TEXT
) WITHOUT ROWID;

""" + MATCHED_USER_SQL + MATCHED_SEARCH_SQL


MATCHED_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS ix_matched_kind_sort ON matched_title (media_kind, sort_title);
CREATE INDEX IF NOT EXISTS ix_matched_decade    ON matched_title (media_kind, decade);
CREATE INDEX IF NOT EXISTS ix_matched_category  ON matched_title (tv_category);
CREATE INDEX IF NOT EXISTS ix_matched_genre     ON matched_title_genre (genre);
CREATE INDEX IF NOT EXISTS ix_matched_country   ON matched_title_country (country);
CREATE INDEX IF NOT EXISTS ix_matched_language  ON matched_title_language (language);
CREATE INDEX IF NOT EXISTS ix_matched_file      ON matched_title_file (file_id);
-- By NCONST, because the primary key already covers the by-title direction.
-- This is the person popup's whole query (§9.11): every owned title one person
-- worked on, which is the opposite direction from the credits column that
-- offers the link.
CREATE INDEX IF NOT EXISTS ix_matched_person    ON matched_title_person (nconst);
-- By LABEL, in the same direction and for the same reason as ix_matched_genre:
-- a rail asks "every owned title carrying `slasher`", which is the opposite of
-- the direction the primary key serves.
CREATE INDEX IF NOT EXISTS ix_matched_wikigenre ON matched_title_wikigenre (wikigenre);
""" + MATCHED_SEARCH_INDEX_SQL


# ============================================================ match_index.db
#
# Disposable, lives in build\, keyed to one catalogue build.  Two tiers because
# the second is expensive and often unnecessary:
#
#   tier 1  media.title + media.original_title         always
#   tier 2  title_akas, restricted to titles in media   only if tier 1 misses
#
# `match_weight` lets an aka score lower than a primary title without needing a
# second table.

#: Bumped whenever the SHAPE of this file changes -- a column added, a table
#: added, a build rule altered.  `index.is_current` refuses an index whose
#: stamp differs, so a new column can never be read as NULL out of an index
#: built before it existed.  This is a different question from
#: `NORMALISE_VERSION`, which is about the CONTENT of `norm_title`, and the two
#: must not be conflated: changing the normaliser leaves the columns alone, and
#: adding a column leaves every existing `norm_title` correct.
#:
#: "3": tier 2 now fills `end_year` on aka rows.  No column changed shape;
#: what changed is what a build RULE puts in one, and an index built under
#: "2" holds NULL there for every aka -- which reads as "no end year" and
#: silently disables the year range for exactly the rows it exists for.
#: A rule change that alters stored content is a shape change for this
#: purpose, and the stamp is the only thing that makes the old file rebuild.
INDEX_VERSION = "3"

INDEX_SQL = """
CREATE TABLE IF NOT EXISTS mindex_entry (
    norm_title    TEXT NOT NULL,
    tconst        TEXT NOT NULL,
    media_kind    TEXT,
    year          INTEGER,
    end_year      INTEGER,
    runtime_min   INTEGER,
    imdb_votes    INTEGER,
    match_weight  REAL
);

-- One row per season of every series the catalogue knows, and the ONLY thing
-- in the index that is not a title lookup.
--
-- **`series_tconst`, never `tconst`.**  `mindex_entry.tconst` and
-- `matched_title_file.episode_tconst` are both in scope wherever this table is
-- read, and all three are IMDb ids of different things.  A bare `tconst` here
-- would join to an episode row as happily as to its series and fail silently.
--
-- `episode_count` answers "can this series hold the episode this file claims?"
-- -- a question `resolve.py` could not ask before, which is how two series
-- both called *The Gifted* stayed 0.0108 apart on a vote-count tiebreak while
-- one of them had no season 2 at all.
--
-- `first_air_year` / `last_air_year` are the years of the season's EPISODES,
-- not the series'.  They are what turns "which season is this folder?" into a
-- lookup: only one Haikyuu!! season aired in 2020.
CREATE TABLE IF NOT EXISTS mindex_season (
    series_tconst   TEXT NOT NULL,
    season_number   INTEGER NOT NULL,
    episode_count   INTEGER,
    first_air_year  INTEGER,
    last_air_year   INTEGER,
    PRIMARY KEY (series_tconst, season_number)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS mindex_meta (
    meta_key    TEXT PRIMARY KEY,
    meta_value  TEXT
) WITHOUT ROWID;
"""

INDEX_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS ix_mindex_norm ON mindex_entry (norm_title);
"""


#: Extensions Scan treats as video.  Everything else is skipped and counted.
VIDEO_EXTENSIONS = frozenset({
    ".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".mpg", ".mpeg",
    ".ts", ".m2ts", ".mts", ".flv", ".webm", ".vob", ".iso", ".divx",
    ".ogv", ".rmvb", ".asf", ".3gp",
})

#: Suffixes that mean "still being written".  Skipped, and counted.
PARTIAL_SUFFIXES = (".part", ".!ut", ".crdownload", ".tmp", ".download")

#: A file modified within this many seconds is deferred to the next scan --
#: probing something mid-copy gives a duration for half a film.
FRESH_SECONDS = 60

#: Thresholds for `resolution_class`, one ladder per axis, and **the higher
#: reading of the two wins.**  Width alone was the rule until 2026-09-02, for
#: a good reason -- a 3840x1600 scope encode is 4K by any sane reading and is
#: under 2160 tall -- and it was wrong in the other direction for the same
#: reason: a 4:3 anime remaster is 1440x1080, full 1080 rows, and width alone
#: called it 720p.  1,228 files in the live library, every 4:3 series in it,
#: read a class below the one they are (Cowboy Bebop's 1998 run at 1448x1080
#: sat beside its 2021 remake and looked like the lesser copy).  Height alone
#: would trade one wrong for the other, so both are asked and neither may
#: lower the answer.  The height floors sit just under the nominal row count,
#: as the width floors sit just under the nominal column count.  Raw width
#: and height are stored too, so changing either ladder is an UPDATE
#: (`probe.reclassify`), not a re-probe.
RESOLUTION_STEPS = ((3200, "4k"), (1800, "1080p"), (1200, "720p"), (0, "sd"))
RESOLUTION_HEIGHT_STEPS = ((1800, "4k"), (1000, "1080p"), (680, "720p"), (0, "sd"))
RESOLUTION_ORDER = ("sd", "720p", "1080p", "4k")


def table_columns(con, table: str) -> set:
    """The column names `table` actually has, or an empty set if it has none.

    Used wherever a database written by an OLDER version of this file is read.
    Every table here is created with `CREATE TABLE IF NOT EXISTS`, which adds a
    missing table but never a missing column, so a file on disk can carry the
    right table name and the wrong shape -- and a `SELECT` naming a column it
    does not have fails the whole read rather than one field.
    """
    try:
        return {str(r[1]) for r in con.execute("PRAGMA table_info(%s)" % table)}
    except Exception:
        return set()


def ensure_columns(con, table: str, columns: dict) -> list:
    """Add any of `columns` (name -> SQL type) the table is missing.

    Returns the names added.  **Additive only, and deliberately so**: an
    `ALTER TABLE ... ADD COLUMN` on a table holding user data cannot lose a
    row, while a rebuild-and-copy can.  `matched_pin` is the case this exists
    for -- it holds decisions a person typed, it is carried forward rather than
    recomputed, and it gained `pin_season` after libraries already existed.
    """
    have = table_columns(con, table)
    if not have:
        return []
    added = []
    for name, sql_type in columns.items():
        if name not in have:
            con.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, sql_type))
            added.append(name)
    return added


def _class_on(ladder, size: int | None) -> str | None:
    if not size:
        return None
    for floor, name in ladder:
        if size >= floor:
            return name
    return "sd"


def resolution_class(width: int | None, height: int | None = None) -> str | None:
    """``sd`` | ``720p`` | ``1080p`` | ``4k`` — the higher reading of the two
    axes — or ``None`` when neither is known.  See `RESOLUTION_STEPS`."""
    readings = [c for c in (_class_on(RESOLUTION_STEPS, width),
                            _class_on(RESOLUTION_HEIGHT_STEPS, height)) if c]
    if not readings:
        return None
    return max(readings, key=RESOLUTION_ORDER.index)
