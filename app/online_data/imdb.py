"""IMDb's seven non-commercial datasets: fetch, then parse into the build DB.

Source and terms: https://developer.imdb.com/non-commercial-datasets/
Files:            https://datasets.imdbws.com/

The datasets are gzipped, tab-separated, UTF-8, one header line, and use the
literal two characters ``\\N`` for null.  They are refreshed daily, which is
why ``net.download`` revalidates rather than assuming a cached copy is stale.

**Licensing is not a detail.**  These files are free for personal and
non-commercial use only.  Nothing in this pipeline may be redistributed, and
the built ``online_data.db`` is as non-commercial as its inputs.

Two things here exist purely to keep a multi-gigabyte load survivable:

* Parsing reads the *compressed* file's position to report progress.  Row
  counts are unknown until the end and byte counts of the decompressed
  stream are meaningless as a fraction, but ``raw.tell()`` against the file
  size is a true percentage and costs nothing.
* Rows are inserted with ``executemany`` in batches.  Per-row ``execute`` on
  ``title.principals`` -- ninety million rows -- is the difference between
  minutes and hours, and it is entirely Python call overhead.
"""

from __future__ import annotations

import gzip
import io
import sqlite3
from pathlib import Path
from typing import Callable, Iterator, NamedTuple

from . import net

BASE_URL = "https://datasets.imdbws.com/"

NULL = r"\N"
BATCH = 50_000


def _i(v: str | None) -> int | None:
    """IMDb integer field -> int or None.  Tolerates junk rather than raising."""
    if v is None:
        return None
    try:
        return int(v)
    except ValueError:
        return None


def _f(v: str | None) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _s(v: str | None) -> str | None:
    return v


class Dataset(NamedTuple):
    name: str          # the file name at datasets.imdbws.com
    table: str         # where its rows land
    columns: tuple[str, ...]
    casts: tuple[Callable, ...]
    approx_gz_mb: int  # only for the pre-flight disk estimate

    @property
    def url(self) -> str:
        return BASE_URL + self.name

    @property
    def insert_sql(self) -> str:
        cols = ", ".join(self.columns)
        marks = ", ".join("?" * len(self.columns))
        # OR REPLACE, not OR IGNORE: re-running a step after a partial load
        # must overwrite what the partial load wrote, not keep it.
        return f"INSERT OR REPLACE INTO {self.table} ({cols}) VALUES ({marks})"


#: Every file IMDb publishes.  Order matters only for progress legibility --
#: the small, interesting ones first, the 90-million-row cast file last, so a
#: run that is going to be cancelled has already produced something useful.
DATASETS: tuple[Dataset, ...] = (
    Dataset(
        "title.basics.tsv.gz", "title",
        ("tconst", "title_type", "primary_title", "original_title",
         "is_adult", "start_year", "end_year", "runtime_minutes", "genres"),
        (_s, _s, _s, _s, _i, _i, _i, _i, _s),
        190,
    ),
    Dataset(
        "title.ratings.tsv.gz", "title_ratings",
        ("tconst", "average_rating", "num_votes"),
        (_s, _f, _i),
        8,
    ),
    Dataset(
        "title.episode.tsv.gz", "title_episode",
        ("tconst", "parent_tconst", "season_number", "episode_number"),
        (_s, _s, _i, _i),
        40,
    ),
    Dataset(
        "title.crew.tsv.gz", "title_crew",
        ("tconst", "directors", "writers"),
        (_s, _s, _s),
        75,
    ),
    Dataset(
        "name.basics.tsv.gz", "name",
        ("nconst", "primary_name", "birth_year", "death_year",
         "primary_professions", "known_for_titles"),
        (_s, _s, _i, _i, _s, _s),
        270,
    ),
    Dataset(
        "title.akas.tsv.gz", "title_akas",
        ("tconst", "ordering", "title", "region", "language",
         "types", "attributes", "is_original_title"),
        (_s, _i, _s, _s, _s, _s, _s, _i),
        330,
    ),
    Dataset(
        "title.principals.tsv.gz", "title_principals",
        ("tconst", "ordering", "nconst", "category", "job", "characters"),
        (_s, _i, _s, _s, _s, _s),
        700,
    ),
)

BY_NAME = {d.name: d for d in DATASETS}

#: Rough decompressed-plus-indexed footprint, for the pre-flight check.  The
#: gz files sum to ~1.6 GB; the database they produce lands near 5x that.
ESTIMATED_DB_BYTES = sum(d.approx_gz_mb for d in DATASETS) * 5 * 1024 * 1024


# ------------------------------------------------------------------- fetch

def fetch(
    dataset: Dataset,
    into: Path,
    on_progress: Callable[[int, int | None], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict:
    """Download one dataset into the cache.  See ``net.download``."""
    return net.download(
        dataset.url,
        into / dataset.name,
        on_progress=on_progress,
        should_cancel=should_cancel,
    )


# ------------------------------------------------------------------- parse

def _rows(path: Path, dataset: Dataset,
          on_progress: Callable[[int, int], None] | None,
          should_cancel: Callable[[], bool] | None) -> Iterator[tuple]:
    """Yield one cast tuple per data line, reporting compressed progress."""
    size = path.stat().st_size
    ncols = len(dataset.columns)

    with open(path, "rb") as raw:
        gz = gzip.GzipFile(fileobj=raw)
        # newline="" so a lone \r inside a title is not treated as a line
        # break; IMDb terminates records with \n and only \n.
        text = io.TextIOWrapper(gz, encoding="utf-8", errors="replace", newline="")
        header = text.readline()
        if not header:
            return

        n = 0
        for line in text:
            if should_cancel is not None and (n & 0xFFFF) == 0 and should_cancel():
                raise net.Cancelled()
            line = line.rstrip("\n")
            if not line:
                continue
            fields = line.split("\t")
            if len(fields) != ncols:
                # Short or long rows do exist.  Pad or clip rather than
                # abandoning the file: one bad line must not cost a 700 MB
                # download.
                fields = (fields + [NULL] * ncols)[:ncols]
            yield tuple(
                cast(None if f == NULL else f)
                for cast, f in zip(dataset.casts, fields)
            )
            n += 1
            if on_progress is not None and (n % 20_000) == 0:
                on_progress(n, raw.tell())

        if on_progress is not None:
            on_progress(n, size)


def load(
    conn: sqlite3.Connection,
    dataset: Dataset,
    path: Path,
    on_progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> int:
    """Parse ``path`` into ``dataset.table``.  Returns the row count.

    The table is cleared first.  A resumed run re-does whichever step it was
    interrupted in, and a half-loaded table plus a fresh load would otherwise
    leave duplicates in the tables that have no primary key -- ``title_akas``
    and ``title_principals`` are exactly that shape.
    """
    conn.execute(f"DELETE FROM {dataset.table}")
    sql = dataset.insert_sql
    batch: list[tuple] = []
    total = 0

    for row in _rows(path, dataset, on_progress, should_cancel):
        batch.append(row)
        if len(batch) >= BATCH:
            conn.executemany(sql, batch)
            total += len(batch)
            batch.clear()
    if batch:
        conn.executemany(sql, batch)
        total += len(batch)

    conn.commit()
    return total
