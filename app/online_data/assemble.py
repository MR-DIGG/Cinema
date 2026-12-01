"""Turn the loaded raw tables into the one table the app reads, then publish.

Everything here is set-based SQL.  Not style: ``media`` is built from roughly
four million titles joined against six Wikidata tables, and doing that a row
at a time in Python would take longer than the download it follows.

Publishing is an atomic rename.  ``online_data.db`` either is the previous
build or is a complete new one -- there is no window in which it is half of
each.  That answers LAYOUT.md §11.4's "can a failed download corrupt the
existing data files": it cannot, because a failed run never touches them.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Callable

from . import schema

Report = Callable[[str], None]


def connect(path: Path, build: bool = True) -> sqlite3.Connection:
    """Open a connection with the build pragmas applied."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=60)
    if build:
        for pragma in schema.BUILD_PRAGMAS:
            conn.execute(pragma)
    conn.executescript(schema.all_schema())
    return conn


# --------------------------------------------------------------- derivation

def _media_types_sql() -> str:
    """The ``titleType`` values that reach ``media``, as a SQL ``IN`` list.

    One helper rather than the same join-and-quote written out twice: the
    membership test decides both which titles become rows and which genre
    pairs are worth exploding, and two copies of it would eventually disagree.
    """
    return ", ".join(f"'{tt}'" for tt in schema.MEDIA_KINDS)


#: The rule that picks one Wikidata item per IMDb title id: the **lowest QID
#: numerically**, which is `CAST(SUBSTR(qid, 2) AS INTEGER)` and not the raw
#: string -- lexically `Q1000` sorts before `Q30`, so a string comparison here
#: picks by digit count rather than by anything meaningful.
_QID_NUM = "CAST(SUBSTR({col}, 2) AS INTEGER)"


def build_wd_primary_item(conn: sqlite3.Connection,
                          report: Report | None = None) -> int:
    """Collapse ``wd_item`` to one row per ``tconst``.

    **`wd_item.tconst` is not unique and cannot be made unique.**  Wikidata is
    finer-grained than IMDb: a series, each of its seasons and each expansion
    of a game are separate items, and all of them may carry the same P345.  On
    the live data 840 IMDb ids carry more than one item, 682 of them on titles
    that reach ``media``, and ``tt2171359`` carries nineteen -- one per year of
    a Brazilian television special that IMDb records as a single series.
    Joining ``title`` to ``wd_item`` on ``tconst`` therefore fans one title
    into nineteen rows, and the build died on
    ``UNIQUE constraint failed: media.id`` after forty minutes of loading.

    **The survivor is the lowest QID numerically**, because Wikidata mints ids
    in creation order: the thing itself is entered first and its seasons,
    editions and expansions accrue later with higher numbers.  Checked against
    the live data rather than assumed -- for ``tt2171359`` it selects
    *Roberto Carlos Especial* over nineteen individual years, and for
    ``tt10793832`` the *Airtel Super Singer* series over nine of its seasons.
    A "richest item" rule would have chosen a season in the second case, so
    completeness of fields is the wrong tie-break; provenance is the right one.

    ``wd_primary_item.tconst`` is a primary key, and **that is the point of
    the table rather than an optimisation.**  If Wikidata ever produces
    something this rule does not collapse, the build fails here, naming the
    rule that failed, instead of half an hour later naming ``media``.
    """
    conn.execute("DELETE FROM wd_primary_item")
    conn.execute(f"""
        INSERT INTO wd_primary_item
            (tconst, qid, label, description, publication_date,
             duration_minutes, image_url, wikipedia_url)
        SELECT w.tconst, w.qid, w.label, w.description, w.publication_date,
               w.duration_minutes, w.image_url, w.wikipedia_url
          FROM wd_item w
          JOIN (SELECT tconst, MIN({_QID_NUM.format(col='qid')}) AS qid_num
                  FROM wd_item
                 WHERE tconst IS NOT NULL AND tconst <> ''
                 GROUP BY tconst) pick
            ON pick.tconst = w.tconst
           AND pick.qid_num = {_QID_NUM.format(col='w.qid')}
    """)
    conn.commit()
    n = conn.execute("SELECT count(*) FROM wd_primary_item").fetchone()[0]
    if report:
        total = conn.execute(
            "SELECT count(*) FROM wd_item WHERE tconst IS NOT NULL "
            "AND tconst <> ''").fetchone()[0]
        report(f"wd_primary_item: {n:,} rows"
               + (f" ({total - n:,} extra item(s) set aside)" if total > n else ""))
    return n


def build_title_genre(conn: sqlite3.Connection, report: Report | None = None) -> int:
    """Explode IMDb's comma-joined ``genres`` into one row per pair.

    A recursive CTE rather than a Python loop over twelve million rows.  The
    string is split on commas inside SQLite, which never materialises the
    intermediate list and never crosses the C/Python boundary per row.

    **Scoped to the title types that reach ``media``.**  Unscoped it produced
    19,847,347 rows on the live data, of which 4,629,427 belonged to a title
    ``media`` contains -- the other 15.2 million were `tvEpisode` genres, and
    §9.7's grouping cannot reach a genre whose title has no row to group. They
    cost a primary-key index over three-quarters more rows than the query ever
    reads, in a file already budgeted at ten gigabytes.
    """
    conn.execute("DELETE FROM title_genre")
    conn.execute(f"""
        WITH RECURSIVE split(tconst, head, rest) AS (
            SELECT tconst,
                   '',
                   genres || ','
              FROM title
             WHERE genres IS NOT NULL AND genres <> ''
               AND title_type IN ({_media_types_sql()})
            UNION ALL
            SELECT tconst,
                   substr(rest, 1, instr(rest, ',') - 1),
                   substr(rest, instr(rest, ',') + 1)
              FROM split
             WHERE rest <> ''
        )
        INSERT OR IGNORE INTO title_genre (tconst, genre)
        SELECT tconst, trim(head) FROM split WHERE head <> ''
    """)
    conn.commit()
    n = conn.execute("SELECT count(*) FROM title_genre").fetchone()[0]
    if report:
        report(f"title_genre: {n:,} rows")
    return n


def build_media(conn: sqlite3.Connection, report: Report | None = None) -> int:
    """The single wide read table.  See ``schema`` for what is and is not in it.

    Country and language each collapse to one value, because the Explore
    filters (§9.4) offer a single choice per dimension.  ``wd_country`` and
    ``wd_language`` remain in the database for anything that later wants the
    full set, and **those two columns are display strings, not answers** --
    a film with three countries has one of them here.

    **The Wikidata side is ``wd_primary_item``, never ``wd_item``.**  The
    latter is keyed by QID and has several rows per IMDb id, so joining it
    here multiplies titles and breaks ``media``'s primary key; see
    ``build_wd_primary_item``.
    """
    kinds = schema.MEDIA_KINDS
    kind_case = " ".join(
        f"WHEN t.title_type = '{tt}' THEN '{k}'" for tt, k in kinds.items()
    )
    types = _media_types_sql()

    conn.execute("DELETE FROM media")
    conn.execute(f"""
        INSERT INTO media (
            id, kind, title_type, title, original_title, year, end_year,
            runtime, adult, genres, category, country, language,
            rating, votes, artwork, overview, wikipedia, qid
        )
        SELECT
            t.tconst,
            CASE {kind_case} ELSE 'movie' END,
            t.title_type,
            t.primary_title,
            t.original_title,
            t.start_year,
            t.end_year,
            COALESCE(t.runtime_minutes, CAST(w.duration_minutes AS INTEGER)),
            COALESCE(t.is_adult, 0),
            t.genres,
            NULL,
            (SELECT c.label FROM wd_country c
              WHERE c.qid = w.qid
              ORDER BY {_QID_NUM.format(col='c.value_qid')} LIMIT 1),
            (SELECT l.label FROM wd_language l
              WHERE l.qid = w.qid
              ORDER BY {_QID_NUM.format(col='l.value_qid')} LIMIT 1),
            r.average_rating,
            r.num_votes,
            w.image_url,
            w.description,
            w.wikipedia_url,
            w.qid
        FROM title t
        LEFT JOIN title_ratings  r ON r.tconst = t.tconst
        LEFT JOIN wd_primary_item w ON w.tconst = t.tconst
        WHERE t.title_type IN ({types})
    """)
    conn.commit()
    n = conn.execute("SELECT count(*) FROM media").fetchone()[0]
    if report:
        report(f"media: {n:,} rows")
    return n


def build_category(conn: sqlite3.Connection, report: Report | None = None) -> None:
    """Fill ``media.category`` for TV: live_action | animated | anime.

    Inferred, because nothing publishes it -- see ``schema``.  Two statements
    rather than one CASE so the anime rule is legible and can be corrected on
    its own: anime is *animated and Japanese*, and the Japanese half comes
    from Wikidata's country of origin, which is the only source here that has
    an opinion about it.
    """
    conn.execute("UPDATE media SET category = NULL WHERE kind <> 'tv'")
    conn.execute("""
        UPDATE media SET category =
            CASE WHEN ',' || COALESCE(genres, '') || ',' LIKE '%,Animation,%'
                 THEN 'animated' ELSE 'live_action' END
        WHERE kind = 'tv'
    """)
    conn.execute(
        """
        UPDATE media SET category = 'anime'
         WHERE kind = 'tv'
           AND category = 'animated'
           AND qid IN (SELECT qid FROM wd_country WHERE value_qid = ?)
        """,
        (schema.QID_JAPAN,),
    )
    conn.commit()
    if report:
        rows = conn.execute(
            "SELECT category, count(*) FROM media WHERE kind='tv' "
            "GROUP BY category ORDER BY 2 DESC"
        ).fetchall()
        report("tv categories: " + ", ".join(f"{c or 'none'} {n:,}" for c, n in rows))


def create_indices(conn: sqlite3.Connection, report: Report | None = None) -> None:
    """After the bulk load, never before.  See ``schema``."""
    for statement in schema.INDEX_SQL.strip().split(";"):
        statement = " ".join(statement.split())
        if not statement:
            continue
        # The token after EXISTS is the index name.  Reported because on the
        # real data set these take minutes each and a readout that shows only
        # "Indexing" for ten minutes looks like a hang.
        tokens = statement.split()
        name = tokens[tokens.index("EXISTS") + 1] if "EXISTS" in tokens else tokens[2]
        if report:
            report(f"index {name}")
        conn.execute(statement)
    conn.commit()


def create_views(conn: sqlite3.Connection) -> None:
    conn.executescript(schema.VIEW_SQL)
    conn.commit()


# ------------------------------------------------------------------- meta

def stamp(conn: sqlite3.Connection, **values: object) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
        [(k, "" if v is None else str(v)) for k, v in values.items()],
    )
    conn.commit()


def record_source(conn: sqlite3.Connection, source: str, name: str,
                  meta: dict, rows: int | None = None) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO source_file "
        "(source, name, url, bytes, etag, last_modified, fetched_at, rows) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (source, name, meta.get("url"), meta.get("bytes"), meta.get("etag"),
         meta.get("last_modified"), meta.get("fetched_at"), rows),
    )
    conn.commit()


# ---------------------------------------------------------------- publish

def publish(build: Path, live: Path, report: Report | None = None) -> int:
    """Finalise the build database and move it into place atomically.

    ``os.replace`` is atomic on both POSIX and Windows, which is the whole
    point: a reader either sees the old file or the new one.  The WAL
    sidecars of the *previous* file are removed first -- leaving a stale
    ``-wal`` beside a replaced database is a genuine corruption risk, and it
    is the one failure mode of this approach.
    """
    conn = sqlite3.connect(str(build), isolation_level=None)
    try:
        for pragma in schema.PUBLISH_PRAGMAS:
            conn.execute(pragma)
        stamp(conn, built_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    finally:
        conn.close()

    for suffix in ("-wal", "-shm"):
        Path(str(live) + suffix).unlink(missing_ok=True)
    for suffix in ("-wal", "-shm"):
        Path(str(build) + suffix).unlink(missing_ok=True)

    os.replace(str(build), str(live))
    size = live.stat().st_size
    if report:
        report(f"published {live} ({size / 1024 / 1024:.0f} MB)")
    return size
