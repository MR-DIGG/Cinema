"""Wikidata, via QLever, restricted to items that carry an IMDb *title* id.

**Why QLever and not query.wikidata.org.**  WDQS enforces a 60-second wall
clock per query.  The pull we need is on the order of a million items with
half a dozen properties each, which no 60-second budget survives; the usual
answer is to chunk with LIMIT/OFFSET and make several hundred paced requests,
which takes hours and is fragile at every boundary.  QLever -- the engine
from the Algorithms and Data Structures group at the University of Freiburg
(Bast & Buchhold, CIKM 2017) -- serves a public Wikidata endpoint that
answers these in seconds and *streams* the result body, so a whole group
arrives in one request and is parsed while it is still being sent.  Its index
is kept current from Wikidata's EventStreams rather than only from the weekly
dumps.  https://qlever.cs.uni-freiburg.de/wikidata

**Why the queries are narrow and numerous rather than one wide one.**  A
single SELECT with six OPTIONAL blocks returns the cross-product of every
multi-valued property: a film with three genres, two countries and two
languages yields twelve rows, and the export inflates by an order of
magnitude for data we would then have to de-duplicate.  One flat query per
property is smaller in total, streams cleanly, gives the readout real
per-step granularity, and lets a failure cost one group instead of the lot.

**Why no ``&&`` appears in any query below.**  QLever's HTTP layer has
mis-parsed request bodies containing ``&&`` as URL parameters
(ad-freiburg/qlever discussion #1135).  We POST form-encoded, which is immune,
but the queries also avoid the operator entirely -- separate FILTER clauses
conjoin identically and cannot regress.

**Scope: ``tt`` only.**  P345 is also carried by people (``nm``), companies
(``co``) and characters (``ch``).  Only title ids join to anything IMDb
publishes about titles, and only titles are what this app shows.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Callable, Iterator, NamedTuple

from . import net

#: Tried in order.  query.wikidata.org is deliberately *not* here: it cannot
#: answer these queries inside its 60-second limit, so listing it would turn a
#: clear "QLever is down, try later" into a long march of timeouts.
#:
#: The public instance moved to ``qlever.dev`` and the Freiburg host now
#: answers **308 Permanent Redirect**.  The new URL is first; the old one is
#: kept as a fallback because it still resolves, and ``net`` now follows the
#: redirect with the POST body intact rather than dying on it.  Should the
#: service move again, the redirect is what saves the run -- not this tuple.
#:
#: Both entries are the same service behind the same reverse proxy, so this
#: tuple is a *rename* fallback and not a mirror: when qlever.dev answers 502
#: the Freiburg host redirects straight back into the same 502.  That is why
#: ``fetch`` retries in time as well as across this tuple -- the tuple alone
#: cannot route around an endpoint that is down.
ENDPOINTS = (
    "https://qlever.dev/api/wikidata",
    "https://qlever.cs.uni-freiburg.de/api/wikidata",
)

#: W3C SPARQL 1.1 TSV.  Chosen over CSV because TSV escapes tabs and newlines
#: inside literals, so a film title containing a newline cannot split a record
#: -- which matters when the parser is reading a stream a megabyte at a time.
ACCEPT = "text/tab-separated-values"

PREFIXES = """PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX schema: <http://schema.org/>
"""

#: Every query starts from this.  Repeated rather than factored into a
#: subquery because QLever optimises the flat form better.
SPINE = """  ?item wdt:P345 ?imdb .
  FILTER(STRSTARTS(?imdb, "tt"))
"""

ENTITY_IRI = "http://www.wikidata.org/entity/"
BATCH = 20_000


# --------------------------------------------------------- TSV term decoding

_ESCAPES = {
    "t": "\t", "n": "\n", "r": "\r", "b": "\b", "f": "\f",
    '"': '"', "'": "'", "\\": "\\",
}


def decode_term(raw: str) -> str | None:
    """One SPARQL-TSV field -> a plain Python string, or None if unbound.

    Handles the four forms the format can produce: ``<iri>``, ``"literal"``
    with optional ``@lang`` or ``^^<datatype>``, a bare numeric, and empty
    for unbound.  IRIs in the Wikidata entity namespace are shortened to the
    bare QID, because that is what every table here stores.
    """
    raw = raw.strip()
    if not raw:
        return None
    if raw[0] == "<" and raw.endswith(">"):
        iri = raw[1:-1]
        if iri.startswith(ENTITY_IRI):
            return iri[len(ENTITY_IRI):]
        return iri
    if raw[0] == '"':
        out: list[str] = []
        i = 1
        n = len(raw)
        while i < n:
            c = raw[i]
            if c == "\\" and i + 1 < n:
                out.append(_ESCAPES.get(raw[i + 1], raw[i + 1]))
                i += 2
                continue
            if c == '"':
                break
            out.append(c)
            i += 1
        return "".join(out)
    if raw.startswith("_:"):
        return None          # blank nodes carry no meaning for us
    return raw               # bare numeric or boolean


def iter_tsv(path: Path,
             on_progress: Callable[[int, int], None] | None = None,
             should_cancel: Callable[[], bool] | None = None
             ) -> Iterator[list[str | None]]:
    """Yield decoded rows from a cached SPARQL-TSV response."""
    size = path.stat().st_size
    with open(path, "r", encoding="utf-8", errors="replace", newline="") as fh:
        if not fh.readline():
            return                     # empty file: no header, no rows
        n = 0
        for line in fh:
            if should_cancel is not None and (n & 0xFFFF) == 0 and should_cancel():
                raise net.Cancelled()
            line = line.rstrip("\n").rstrip("\r")
            if not line:
                continue
            yield [decode_term(f) for f in line.split("\t")]
            n += 1
            if on_progress is not None and (n % 10_000) == 0:
                on_progress(n, fh.buffer.tell() if hasattr(fh, "buffer") else 0)
        if on_progress is not None:
            on_progress(n, size)


# ------------------------------------------------------------ query groups

class Group(NamedTuple):
    key: str            # cache file stem, step id, state key
    label: str          # what the readout says
    sparql: str
    sql: str            # how one decoded row is written
    arity: int          # expected columns; short rows are dropped

    @property
    def filename(self) -> str:
        return f"{self.key}.tsv"


def _scalar(prop: str) -> str:
    return PREFIXES + "SELECT ?item ?v WHERE {\n" + SPINE + f"  ?item {prop} ?v .\n}}"


def _labelled(prop: str) -> str:
    return (
        PREFIXES + "SELECT ?item ?v ?vl WHERE {\n" + SPINE
        + f"  ?item {prop} ?v .\n"
        + '  OPTIONAL { ?v rdfs:label ?vl . FILTER(LANG(?vl) = "en") }\n}'
    )


def _upsert(column: str, keep: str) -> str:
    """Write one scalar onto ``wd_item`` without disturbing the other columns.

    ``keep`` decides what happens when Wikidata gives an item several values
    -- and it usually does: a film has a publication date per country and a
    description per language.  Rows arrive in no guaranteed order, so
    "whatever came last" would make the build non-deterministic.
    """
    return (
        f"INSERT INTO wd_item (qid, {column}) VALUES (?, ?) "
        f"ON CONFLICT(qid) DO UPDATE SET {column} = {keep}"
    )


_FIRST = "COALESCE(wd_item.{c}, excluded.{c})"
_EARLIEST = (
    "CASE WHEN wd_item.{c} IS NULL THEN excluded.{c} "
    "WHEN excluded.{c} < wd_item.{c} THEN excluded.{c} "
    "ELSE wd_item.{c} END"
)


def _link_sql(table: str) -> str:
    return f"INSERT OR IGNORE INTO {table} (qid, value_qid, label) VALUES (?, ?, ?)"


GROUPS: tuple[Group, ...] = (
    # The spine.  Must run first: every other group upserts onto rows this
    # one creates, and it is also the only group that carries the IMDb id.
    Group(
        # NOT "identity".  Every failure in this package is reported as
        # "<key>: <error>", and this module also sends
        # ``Accept-Encoding: identity`` on every request -- so a transport
        # failure in this group printed ``identity: HTTP Error 308``, which
        # reads as a content-encoding fault and sent a debugging session after
        # the wrong thing.  §16's rule is that a name must be unambiguous
        # standing alone, and this one was not.
        "imdb_id", "Wikidata · IMDb ids",
        PREFIXES + "SELECT ?item ?imdb WHERE {\n" + SPINE + "}",
        # Upsert, not INSERT OR REPLACE: a resumed run can re-execute this
        # group after the scalar groups have already written label, image and
        # the rest, and REPLACE would blank every one of those columns.
        "INSERT INTO wd_item (qid, tconst) VALUES (?, ?) "
        "ON CONFLICT(qid) DO UPDATE SET tconst = excluded.tconst",
        2,
    ),
    Group(
        "label", "Wikidata · titles",
        PREFIXES + 'SELECT ?item ?v WHERE {\n' + SPINE
        + '  ?item rdfs:label ?v .\n  FILTER(LANG(?v) = "en")\n}',
        _upsert("label", _FIRST.format(c="label")), 2,
    ),
    Group(
        "description", "Wikidata · descriptions",
        PREFIXES + 'SELECT ?item ?v WHERE {\n' + SPINE
        + '  ?item schema:description ?v .\n  FILTER(LANG(?v) = "en")\n}',
        _upsert("description", _FIRST.format(c="description")), 2,
    ),
    Group(
        "publication", "Wikidata · release dates",
        _scalar("wdt:P577"),
        _upsert("publication_date", _EARLIEST.format(c="publication_date")), 2,
    ),
    Group(
        "duration", "Wikidata · runtimes",
        _scalar("wdt:P2047"),
        _upsert("duration_minutes", _FIRST.format(c="duration_minutes")), 2,
    ),
    Group(
        "image", "Wikidata · artwork",
        _scalar("wdt:P18"),
        _upsert("image_url", _FIRST.format(c="image_url")), 2,
    ),
    Group(
        "wikipedia", "Wikidata · Wikipedia links",
        PREFIXES + "SELECT ?item ?v WHERE {\n" + SPINE
        + "  ?v schema:about ?item .\n"
        + "  ?v schema:isPartOf <https://en.wikipedia.org/> .\n}",
        _upsert("wikipedia_url", _FIRST.format(c="wikipedia_url")), 2,
    ),
    Group("genre", "Wikidata · genres", _labelled("wdt:P136"),
          _link_sql("wd_genre"), 3),
    Group("country", "Wikidata · countries", _labelled("wdt:P495"),
          _link_sql("wd_country"), 3),
    Group("language", "Wikidata · languages", _labelled("wdt:P364"),
          _link_sql("wd_language"), 3),
    Group("type", "Wikidata · kinds", _labelled("wdt:P31"),
          _link_sql("wd_type"), 3),
    # One UNION rather than six round trips.  Every arm binds ?src so the
    # rows arrive already tagged and no post-processing is needed.
    Group(
        "external", "Wikidata · other database ids",
        PREFIXES + "SELECT ?item ?src ?v WHERE {\n" + SPINE + """  {
    { ?item wdt:P4947 ?v . BIND("tmdb_movie" AS ?src) }
    UNION { ?item wdt:P4983 ?v . BIND("tmdb_tv" AS ?src) }
    UNION { ?item wdt:P4835 ?v . BIND("tvdb" AS ?src) }
    UNION { ?item wdt:P1258 ?v . BIND("rotten_tomatoes" AS ?src) }
    UNION { ?item wdt:P1874 ?v . BIND("netflix" AS ?src) }
    UNION { ?item wdt:P1712 ?v . BIND("metacritic" AS ?src) }
  }
}""",
        "INSERT OR IGNORE INTO wd_external_id (qid, source, value) VALUES (?, ?, ?)",
        3,
    ),
)

BY_KEY = {g.key: g for g in GROUPS}


# ------------------------------------------------------------------- fetch

def fetch(
    group: Group,
    into: Path,
    on_progress: Callable[[int, int | None], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_note: Callable[[str], None] | None = None,
) -> Path:
    """Run one group's query and stream the TSV response into the cache.

    Written to ``.part`` and renamed on completion, so an interrupted stream
    can never be mistaken for a complete answer -- there is no Content-Length
    on a chunked SPARQL export to check the size against afterwards.

    **Retried, endpoints inside attempts.**  ``net.download`` has always backed
    off and tried again; this path had not, so one 502 from a public endpoint
    under load discarded a build that had already spent forty minutes loading
    IMDb.  The order matters: every mirror is asked once before any waiting
    happens, because a mirror that is up right now beats a wait, and the wait
    only earns its place when they are *all* refusing.
    """
    into.mkdir(parents=True, exist_ok=True)
    dest = into / group.filename
    part = dest.with_name(dest.name + ".part")

    last_error: Exception | None = None
    for attempt in range(net.MAX_RETRIES):
        # Whether anything this time round was worth waiting out.  A pass in
        # which every endpoint said "your query is wrong" is not slow, it is
        # finished, and sleeping thirty-two seconds before saying so helps
        # nobody.
        transient = False

        for endpoint in ENDPOINTS:
            landed = {"url": endpoint}

            def _redirected(final: str, _landed=landed) -> None:
                _landed["url"] = final
                if on_note is not None:
                    on_note(f"endpoint redirected to {final}")

            try:
                received = 0
                with open(part, "wb") as fh:
                    for chunk in net.post_stream(
                        endpoint, {"query": group.sparql}, ACCEPT,
                        should_cancel, on_redirect=_redirected,
                    ):
                        fh.write(chunk)
                        received += len(chunk)
                        if on_progress:
                            on_progress(received, None)
                _reject_error_body(part)
                part.replace(dest)
                net.write_meta(dest, {
                    "url": landed["url"],
                    "bytes": dest.stat().st_size,
                    "query": group.key,
                })
                return dest
            except net.Cancelled:
                raise
            except Exception as exc:        # noqa: BLE001 - try the next mirror
                last_error = exc
                part.unlink(missing_ok=True)
                transient = transient or net.is_retryable(exc)
                if on_note is not None:
                    more = (" — trying the next endpoint"
                            if endpoint != ENDPOINTS[-1] else "")
                    on_note(f"{endpoint} failed ({exc}){more}")

        if not transient or attempt == net.MAX_RETRIES - 1:
            break

        delay = net.retry_delay(attempt, last_error)
        if on_note is not None:
            on_note(f"every endpoint is busy — retrying in {delay:.0f}s "
                    f"(attempt {attempt + 2} of {net.MAX_RETRIES})")
        net.sleep_cancellable(delay, should_cancel)

    # ``group.label`` and not ``group.key``: the key is a cache-file stem and
    # reads as jargon in a sentence a user sees.  See §16 on ``imdb_id``.
    raise net.TransferError(f"{group.label}: {last_error}")


def _reject_error_body(path: Path) -> None:
    """A SPARQL engine can answer 200 with a JSON error object.

    Cheap to check and expensive to miss: without it, a syntax error would be
    cached as a valid empty result and the build would quietly produce a
    database with no Wikidata in it at all.
    """
    with open(path, "rb") as fh:
        head = fh.read(1)
    if head == b"{":
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            raise net.TransferError("endpoint returned an error: " + fh.read(600))


# -------------------------------------------------------------------- load

def load(
    conn: sqlite3.Connection,
    group: Group,
    path: Path,
    on_progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> int:
    """Parse one cached group response into its table."""
    batch: list[tuple] = []
    total = 0
    for row in iter_tsv(path, on_progress, should_cancel):
        if len(row) < group.arity or row[0] is None:
            continue
        batch.append(tuple(row[:group.arity]))
        if len(batch) >= BATCH:
            conn.executemany(group.sql, batch)
            total += len(batch)
            batch.clear()
    if batch:
        conn.executemany(group.sql, batch)
        total += len(batch)
    conn.commit()
    return total
