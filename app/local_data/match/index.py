"""The normalised title index Match looks candidates up in.

**Why this exists at all.**  The catalogue has no normalised-title column, and
Match is not allowed to add one -- writing to ``online_data.db`` would mean a
rescan could invalidate the catalogue, which is the one thing the three-file
split exists to prevent.  So the index is built beside it, in ``build\\``,
keyed to the catalogue build it came from and rebuilt only when that changes.

**Why it lives in ``build\\`` and not in ``matched_data.db``.**  It is roughly
a gigabyte of derived data the app never reads.  The library is the file Home
and Explore open on every launch; it has no business carrying an index that
only Match uses.

**Two tiers, because the second is expensive and usually unnecessary.**

    tier 1   media.title + media.original_title      always, ~8M rows
    tier 2   title_akas, restricted to titles that   only when tier 1 leaves
             appear in media, region US/GB/XWW or    misses -- this is what
             flagged original                        catches foreign releases

Tier 2 is where most of the size and most of the build time is, and a library
of English-language releases never needs it.  Deciding that *after* tier 1 has
run costs one query and saves several minutes on the common case.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Callable

from .. import schema
from ..protocol import Cancelled
from .parse import NORMALISE_VERSION, normalise

#: Rows pulled from the catalogue per round trip.  Large enough that the
#: Python loop is not dominated by cursor overhead.
CHUNK = 50_000

#: An aka scores below a primary title: it is a real name for the film, but a
#: less likely one for a release to have used.
WEIGHT_PRIMARY = 1.0
WEIGHT_ORIGINAL = 0.95
WEIGHT_AKA = 0.7

#: Regions whose alternate titles are worth indexing.  Everything is a
#: trade-off against index size; these three cover English-language releases
#: plus the "worldwide" bucket.
AKA_REGIONS = ("US", "GB", "XWW")


def catalogue_built_at(online_db: Path) -> str | None:
    """The catalogue's build stamp, or ``None`` if there is no usable file."""
    if not online_db.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{online_db}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error:
        return None
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'built_at'").fetchone()
        return str(row[0]) if row and row[0] else "unstamped"
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _open_index(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    for pragma in schema.BUILD_PRAGMAS:
        conn.execute(pragma)
    conn.executescript(schema.INDEX_SQL)
    return conn


def _stamp(conn: sqlite3.Connection, **values: object) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO mindex_meta (meta_key, meta_value) VALUES (?,?)",
        [(k, "" if v is None else str(v)) for k, v in values.items()],
    )


def is_current(index_db: Path, built_at: str, tier: int = 1) -> bool:
    """True when the existing index was built from this catalogue, at this tier."""
    if not index_db.exists():
        return False
    try:
        conn = sqlite3.connect(f"file:{index_db}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error:
        return False
    try:
        rows = dict(conn.execute(
            "SELECT meta_key, meta_value FROM mindex_meta").fetchall())
        # An index without a normalise_version stamp was built by version "1"
        # of normalise() -- the function as it stood before stamping began --
        # so a missing stamp reads as "1" rather than as current.  This is
        # what makes a future normalise() change force the rebuild it needs
        # instead of silently reusing an index built by the old function.
        return (rows.get("catalogue_built_at") == built_at
                and int(rows.get("tier") or 0) >= tier
                and rows.get("complete") == "1"
                and rows.get("normalise_version", "1") == NORMALISE_VERSION
                # An index without an index_version stamp predates the stamp,
                # which means it also predates `end_year` and `mindex_season`.
                # Reading it would hand the scorer NULL for columns it now
                # relies on -- silently, because a missing column reads as no
                # evidence rather than as an error.
                and rows.get("index_version", "1") == schema.INDEX_VERSION)
    except (sqlite3.Error, ValueError):
        return False
    finally:
        conn.close()


def _build_seasons(conn: sqlite3.Connection) -> int:
    """Fill `mindex_season` from the catalogue's raw `title_episode`.

    **Built from `title_episode`, not from `media`.**  `media` drops episode
    rows -- that is the point of it -- so the only place a season's shape
    exists is the raw table, joined back to `title` for the episodes' own air
    years.  ~376,000 rows against `mindex_entry`'s ~8 million, so it costs
    nothing measurable to build or to carry.

    One statement rather than a Python loop because it is a pure aggregate and
    SQLite is already holding both tables.
    """
    conn.execute("DELETE FROM mindex_season")
    conn.execute(
        "INSERT INTO mindex_season "
        " (series_tconst, season_number, episode_count, first_air_year,"
        "  last_air_year) "
        "SELECT e.parent_tconst, e.season_number, COUNT(*),"
        "       MIN(t.start_year), MAX(t.start_year) "
        "  FROM cat.title_episode e "
        "  LEFT JOIN cat.title t ON t.tconst = e.tconst "
        " WHERE e.parent_tconst IS NOT NULL AND e.season_number IS NOT NULL "
        " GROUP BY e.parent_tconst, e.season_number")
    return conn.execute("SELECT count(*) FROM mindex_season").fetchone()[0]


def build_tier1(index_db: Path, online_db: Path, built_at: str,
                report_progress: Callable[[int, int], None] | None = None,
                should_cancel: Callable[[], bool] | None = None) -> int:
    """Primary and original titles from ``media``.  Rebuilds from empty."""
    for suffix in ("", "-wal", "-shm"):
        Path(str(index_db) + suffix).unlink(missing_ok=True)

    conn = _open_index(index_db)
    try:
        conn.execute(f"ATTACH DATABASE ? AS cat", (f"file:{online_db}?mode=ro",))
    except sqlite3.Error:
        # Older SQLite builds refuse a URI in ATTACH when uri= was not set on
        # connect; fall back to the plain path (read-only by discipline).
        conn.execute("ATTACH DATABASE ? AS cat", (str(online_db),))

    try:
        total = conn.execute("SELECT count(*) FROM cat.media").fetchone()[0]
        cur = conn.execute(
            "SELECT id, title, original_title, kind, year, end_year, runtime, "
            "       votes FROM cat.media")

        done = 0
        conn.execute("BEGIN")
        while True:
            if should_cancel and should_cancel():
                conn.execute("COMMIT")
                raise Cancelled()
            rows = cur.fetchmany(CHUNK)
            if not rows:
                break

            batch = []
            for r in rows:
                tconst, title, original, kind, year, end_year, runtime, votes = r
                primary_norm = normalise(title or "")
                if primary_norm:
                    batch.append((primary_norm, tconst, kind, year, end_year,
                                  runtime, votes, WEIGHT_PRIMARY))
                original_norm = normalise(original or "")
                if original_norm and original_norm != primary_norm:
                    batch.append((original_norm, tconst, kind, year, end_year,
                                  runtime, votes, WEIGHT_ORIGINAL))

            conn.executemany(
                "INSERT INTO mindex_entry "
                "(norm_title, tconst, media_kind, year, end_year, runtime_min, "
                " imdb_votes, match_weight) VALUES (?,?,?,?,?,?,?,?)", batch)
            done += len(rows)
            if report_progress:
                report_progress(done, total)
        conn.execute("COMMIT")

        conn.executescript(schema.INDEX_INDEX_SQL)
        seasons = _build_seasons(conn)
        n = conn.execute("SELECT count(*) FROM mindex_entry").fetchone()[0]
        _stamp(conn, catalogue_built_at=built_at, tier=1, complete="1",
               entries=n, seasons=seasons,
               normalise_version=NORMALISE_VERSION,
               index_version=schema.INDEX_VERSION)
        return n
    finally:
        try:
            conn.execute("DETACH DATABASE cat")
        except sqlite3.Error:
            pass
        conn.close()


def build_tier2(index_db: Path, online_db: Path, built_at: str,
                report_progress: Callable[[int, int], None] | None = None,
                should_cancel: Callable[[], bool] | None = None) -> int:
    """Add alternate titles.  Only called when tier 1 left files unmatched."""
    conn = _open_index(index_db)
    conn.execute("ATTACH DATABASE ? AS cat", (str(online_db),))
    try:
        placeholders = ",".join("?" for _ in AKA_REGIONS)
        where = (f"(a.region IN ({placeholders}) OR a.is_original_title = 1)")

        total = conn.execute(
            f"SELECT count(*) FROM cat.title_akas a "
            f"JOIN cat.media m ON m.id = a.tconst WHERE {where}",
            AKA_REGIONS).fetchone()[0]

        # ``end_year`` travels with the aka, or the year-range rule
        # (`resolve._year_delta`) has nothing to fire on for exactly the rows
        # it was written for: *Haikyuu!!: To the Top* is an aka of a series
        # stamped 2014-2020, and without the end year its 2020 folder took
        # P_YEAR_WRONG against 2014 and parked 25 files at 0.39.  The tier-1
        # rows always carried it; the tier-2 INSERT simply left the column
        # out, and every scoring check passed because none of them reads the
        # index.
        cur = conn.execute(
            f"SELECT a.title, m.id, m.kind, m.year, m.end_year, m.runtime, "
            f"       m.votes "
            f"  FROM cat.title_akas a "
            f"  JOIN cat.media m ON m.id = a.tconst "
            f" WHERE {where}", AKA_REGIONS)

        done = 0
        conn.execute("BEGIN")
        while True:
            if should_cancel and should_cancel():
                conn.execute("COMMIT")
                raise Cancelled()
            rows = cur.fetchmany(CHUNK)
            if not rows:
                break
            batch = []
            for title, tconst, kind, year, end_year, runtime, votes in rows:
                norm = normalise(title or "")
                if norm:
                    batch.append((norm, tconst, kind, year, end_year, runtime,
                                  votes, WEIGHT_AKA))
            conn.executemany(
                "INSERT INTO mindex_entry "
                "(norm_title, tconst, media_kind, year, end_year, runtime_min, "
                " imdb_votes, match_weight) VALUES (?,?,?,?,?,?,?,?)", batch)
            done += len(rows)
            if report_progress:
                report_progress(done, total)
        conn.execute("COMMIT")

        n = conn.execute("SELECT count(*) FROM mindex_entry").fetchone()[0]
        _stamp(conn, catalogue_built_at=built_at, tier=2, complete="1",
               entries=n, normalise_version=NORMALISE_VERSION,
               index_version=schema.INDEX_VERSION)
        return n
    finally:
        try:
            conn.execute("DETACH DATABASE cat")
        except sqlite3.Error:
            pass
        conn.close()


class Lookup:
    """Read side of the index.  One prepared query, held open for the run."""

    def __init__(self, index_db: Path) -> None:
        self._conn = sqlite3.connect(f"file:{index_db}?mode=ro", uri=True, timeout=10)
        self._conn.row_factory = sqlite3.Row

    def candidates(self, norm_title: str, limit: int = 60) -> list[sqlite3.Row]:
        if not norm_title:
            return []
        return self._conn.execute(
            "SELECT tconst, media_kind, year, end_year, runtime_min, "
            "       imdb_votes, match_weight "
            "  FROM mindex_entry WHERE norm_title = ? "
            " ORDER BY match_weight DESC, imdb_votes DESC LIMIT ?",
            (norm_title, limit),
        ).fetchall()

    def titles_named(self, norm_title: str) -> list[sqlite3.Row]:
        """Every title of exactly this name, for `second_look`.

        `candidates` stops at sixty, best known first, which is right for a
        scorer that ranks and wrong for a caller that is looking for the one
        row whose year and length agree: a common name has hundreds.
        """
        if not norm_title:
            return []
        return self._conn.execute(
            "SELECT tconst, media_kind, year, end_year, runtime_min, imdb_votes"
            "  FROM mindex_entry WHERE norm_title = ?",
            (norm_title,)).fetchall()

    def seasons(self, series_tconst: str) -> dict:
        """``{season_number: (episode_count, first_air_year, last_air_year)}``.

        Empty for a film, for a series the catalogue holds no episodes for, and
        for an index built before `mindex_season` existed -- all three read the
        same way on purpose: **absence is never evidence.**  A caller that
        cannot tell "this series has no season 2" from "this index does not
        know" must treat both as "no opinion", or an old index would start
        disqualifying candidates it simply has no data about.
        """
        if not series_tconst:
            return {}
        try:
            rows = self._conn.execute(
                "SELECT season_number, episode_count, first_air_year,"
                "       last_air_year FROM mindex_season "
                " WHERE series_tconst = ?", (series_tconst,)).fetchall()
        except sqlite3.Error:
            return {}
        return {int(r[0]): (r[1], r[2], r[3]) for r in rows}

    def close(self) -> None:
        try:
            self._conn.close()
        except sqlite3.Error:
            pass
