"""What the household says about a title, when it disagrees with the library.

``LAYOUT.md`` §9.7's Modify mark writes here and nothing else does.  One claim
is one sentence — *this film is adult*, *this one is Christmas* — and the file
holds **only the claims that differ from what ``matched_data.db`` already
says**.  That is the whole design, and three properties fall out of it:

* The file is the size of the disagreement, so every query can carry it as a
  parameter instead of joining a second database (§10.2, ``library.py``).
* Ticking and unticking are the same operation: write when the answer differs,
  delete when it agrees.
* A **negative** claim is expressible.  IMDb marks exactly one title in the
  real library ``is_adult``; saying "no it is not" has to be storable, or the
  catalogue would always win an argument it cannot lose.

**Not in ``matched_data.db``, and not for tidiness.**  Match rebuilds that file
from scratch on every run and §10.2 keeps a deliberate list of the two things
carried across it.  A claim somebody typed does not belong on a list where
being forgotten is a one-line mistake, so it lives beside ``profiles.json`` and
``user_log.db`` — the third file here that nothing can rebuild.

**No ``account_id``, and that is the load-bearing difference from
``user_log.db``.**  A review belongs to the person who wrote it; "this film is
adult" is a claim about the film, true for the household or not at all.  What
*should* differ between a grown-up's profile and a child's is Hide's defaults,
which already live per-profile.  Everything upstream follows from this line —
it is why the Modify mark sits in the highlight band's identity column, with
the library's own facts, and **not** beside ``Logged``, which is per-account.

**No dates.**  §17.1 makes the same call for the log and gives the reason:
nothing reads a timestamp here, and a column with no reader is a column that
drifts unnoticed.

Two kinds of tag, one table:

===========  =========================================================
``shadow``   Stands in front of a column the library already has —
             ``adult`` shadows ``matched_title.is_adult``.  Both
             directions are meaningful.
``plain``    An axis the library never had — ``christmas``.  The
             library's answer is always *no*, so unticking deletes.
===========  =========================================================

Built on the **GUI thread** and only ``open()``-ed on the boot thread, exactly
as ``UserProfile`` and ``Library`` are, for §10.3's reason: a ``QObject`` that
takes the boot thread's affinity emits ``tags_changed`` into a thread that no
longer exists, which looks precisely like a UI that ignores the user.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal

# The catalogue's copy, the one ``profile.py`` imports — §10.3 records that
# there are two ``paths.py`` on purpose and that a user-data file should not
# add a third caller of the other one.  This file lives beside
# ``profiles.json`` and is written by the same kind of gesture, so it resolves
# its folder the same way.
from .online_data.paths import data_dir

SCHEMA_VERSION = 2

#: The one tag the app ships with, and the one the Modify menu pins to its
#: first row.  Named here rather than spelled in four widgets — §16.
ADULT = "adult"

# ========================================================= where a word came
# from.  **The vocabulary has four origins and they are not interchangeable**,
# which is the whole reason this column exists: without it the tag ``western``
# and ``matched_title_genre.genre`` = ``Western`` are two unrelated strings,
# and a title the household called a Western would never reach the Western
# rail.  Ian's instruction, 2026-08-24: *keep things separate*.

#: ``adult`` — shipped by the app, standing in front of a column.
SOURCE_APP = "app"
#: IMDb's own genre vocabulary.  **These and only these feed the genre axis**
#: — the rails, the count and the Filter list — because that axis is
#: ``matched_title_genre``, and ``tag_label`` holds the value spelled exactly
#: as the library spells it, which is what makes the union possible at all.
SOURCE_IMDB_GENRE = "imdb genre"
#: Wikidata P136 subgenres.  A separate axis on purpose: there are ninety-six
#: of them and *Slasher* is not a rail, it is a shelf.  They behave exactly
#: like a typed tag and differ only in having been offered rather than
#: invented.
SOURCE_SUBGENRE = "wikidata subgenre"
#: Typed by the person, in the Modify popup's create field.
SOURCE_USER = "user"

#: The sources whose claims change **what a query returns**, rather than only
#: what the mark and the menu show.  ``adult`` shadows a column ``_WHERE``
#: filters on; an IMDb genre joins the axis the rails are built from.  A
#: subgenre or a typed tag changes neither, so a page repaints the band in
#: place and leaves the rails standing.
STRUCTURAL_SOURCES = (SOURCE_APP, SOURCE_IMDB_GENRE)

#: The Modify menu's last row.  **Not a tag**, and it cannot collide with one:
#: ``slug()`` keeps names to lowercase letters, digits, spaces and hyphens, so
#: no label a user types can ever produce this key.
MORE_KEY = "+more"

#: How many learned rows sit between Adult and More… — the band's own height is
#: what fixes it at two (``theme.py`` §8.13).
LEARNED_ROWS = 2

#: How far a challenger must beat an incumbent by to take its row.  One is not
#: enough: two tags at 11 and 10 would swap places as the user worked, moving a
#: row their hand has already learned.
LEARNED_MARGIN = 2

_SLUG_STRIP = re.compile(r"[^a-z0-9 \-]+")
_SLUG_SPACE = re.compile(r"\s+")


def slug(label: str) -> str:
    """A label as a key: lowercase, punctuation dropped, spaces collapsed.

    The key is what the file and every query hold; the label is only ever
    painted.  Keeping them apart means renaming *Kids OK* to *Kids ok* is a
    display change and not a migration — and it is what guarantees
    ``MORE_KEY`` can never be minted by typing.
    """
    text = _SLUG_SPACE.sub(" ", _SLUG_STRIP.sub("", label.strip().lower()))
    return text.strip()


assert slug(MORE_KEY) != MORE_KEY


def user_tag_db(create_parent: bool = False) -> Path:
    """The one file.  Beside ``profiles.json``, and ``create_parent`` False for
    the reason ``profiles_json`` gives: asking where it *would* live must not
    mint ``%LOCALAPPDATA%\\Cinéma``."""
    return data_dir(create=create_parent) / "user_tag.db"


_SCHEMA = """
CREATE TABLE IF NOT EXISTS tag_def (
    tag_name       TEXT PRIMARY KEY,
    tag_label      TEXT NOT NULL,
    tag_kind       TEXT NOT NULL,          -- shadow | plain
    shadow_column  TEXT,                   -- 'is_adult', or NULL for plain
    tag_source     TEXT NOT NULL DEFAULT 'user'   -- see SOURCE_* above
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS tag_claim (
    media_id     TEXT NOT NULL,            -- = matched_title.tconst
    tag_name     TEXT NOT NULL,
    claim_value  INTEGER NOT NULL,         -- 1 = it is · 0 = it is not
    PRIMARY KEY (media_id, tag_name)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS tag_claim_by_tag
    ON tag_claim (tag_name, claim_value);

CREATE TABLE IF NOT EXISTS tag_meta ( schema_version INTEGER NOT NULL );
"""

#: The app's own tags.  ``hidden`` is deliberately absent until §13 answers
#: whether it exists at all.
_SEED_APP = ((ADULT, "Adult", "shadow", "is_adult", SOURCE_APP),)

#: **IMDb's published genre vocabulary**, and the reason it is a literal here
#: rather than a ``SELECT DISTINCT`` off the library: §9.4's "derive the
#: options from the data" is a rule about *what you may filter by*, and this is
#: a different question — *what you may say* — where deriving would make a
#: genre unaddable precisely because no title has it yet.  Twenty-seven, not
#: twenty-eight: **IMDb's own ``Adult`` genre is omitted** because ``slug()``
#: would mint the key ``adult``, which the app already spends on the shadow tag
#: over ``matched_title.is_adult``.  They are different facts — IMDb marks one
#: title in this library ``is_adult`` and files rather more under the genre —
#: and the collision is silent, so the omission is deliberate and recorded.
_IMDB_GENRES = (
    "Action", "Adventure", "Animation", "Biography", "Comedy", "Crime",
    "Documentary", "Drama", "Family", "Fantasy", "Film-Noir", "Game-Show",
    "History", "Horror", "Music", "Musical", "Mystery", "News", "Reality-TV",
    "Romance", "Sci-Fi", "Short", "Sport", "Talk-Show", "Thriller", "War",
    "Western",
)

#: **Wikidata P136 subgenres**, measured against the real catalogue on
#: 2026-08-24: every label carried by **ten or more owned titles**, minus the
#: ones that merely restate an IMDb genre (*drama film*, *action film*) and the
#: ones that describe a format rather than a kind (*… television series*).
#: Ninety-six words, and the tail below ten is a long one — 392 labels exist in
#: total, 280 of them on two titles or more, which is why there is a floor at
#: all.  Regenerate with, on a machine that has the catalogue:
#:
#: ``SELECT g.label, COUNT(DISTINCT t.tconst) n FROM matched_title t
#:   JOIN wd_genre g ON g.qid = t.wikidata_qid GROUP BY g.label HAVING n >= 10``
#:
#: **Seeded as vocabulary only — no claims are written.** Wikidata knowing that
#: 226 titles are Christmas films is a *library* fact; putting 226 rows in this
#: file would be catalogue data in the one place Match can never refresh, and
#: the file would stop being the size of the disagreement.  If those facts are
#: wanted on screen they belong in ``matched_data.db`` via Match, not here.
_SUBGENRES = (
    ("comedy drama", "Comedy drama"), ("christmas", "Christmas"),
    ("teen", "Teen"), ("biographical", "Biographical"),
    ("childrens", "Children's"), ("superhero", "Superhero"),
    ("romantic comedy", "Romantic comedy"), ("dystopian", "Dystopian"),
    ("buddy", "Buddy"), ("coming-of-age", "Coming-of-age"),
    ("lgbtq-related", "LGBTQ-related"), ("slasher", "Slasher"),
    ("crime thriller", "Crime thriller"), ("comedy horror", "Comedy horror"),
    ("suspense", "Suspense"), ("post-apocalyptic", "Post-apocalyptic"),
    ("monster", "Monster"), ("spy", "Spy"), ("neo-noir", "Neo-noir"),
    ("historical", "Historical"), ("heist", "Heist"), ("ghost", "Ghost"),
    ("independent", "Independent"), ("crime drama", "Crime drama"),
    ("time-travel", "Time-travel"), ("kaiju", "Kaiju"),
    ("action thriller", "Action thriller"), ("vampire", "Vampire"),
    ("black comedy", "Black comedy"), ("flashback", "Flashback"),
    ("martial arts", "Martial arts"),
    ("psychological thriller", "Psychological thriller"),
    ("parody", "Parody"), ("zombie", "Zombie"), ("splatter", "Splatter"),
    ("disaster", "Disaster"), ("melodrama", "Melodrama"),
    ("action comedy", "Action comedy"), ("epic", "Epic"),
    ("psychological drama", "Psychological drama"),
    ("detective", "Detective"), ("cyberpunk", "Cyberpunk"),
    ("supernatural horror", "Supernatural horror"),
    ("vigilante", "Vigilante"), ("buddy cop", "Buddy cop"),
    ("erotic", "Erotic"), ("cinematic fairy tale", "Cinematic fairy tale"),
    ("prison", "Prison"), ("sword and sorcery", "Sword and sorcery"),
    ("girls with guns", "Girls with guns"),
    ("exploitation", "Exploitation"),
    ("sword-and-sandal", "Sword-and-sandal"),
    ("psychological horror", "Psychological horror"), ("trial", "Trial"),
    ("treasure hunt", "Treasure hunt"), ("gangster", "Gangster"),
    ("swashbuckler", "Swashbuckler"), ("survival", "Survival"),
    ("ninja", "Ninja"), ("biopunk", "Biopunk"), ("werewolf", "Werewolf"),
    ("supernatural", "Supernatural"), ("medieval", "Medieval"),
    ("pirate", "Pirate"), ("historical drama", "Historical drama"),
    ("found footage", "Found footage"), ("animated", "Animated"),
    ("alien invasion", "Alien invasion"), ("road", "Road"),
    ("apocalyptic", "Apocalyptic"), ("period drama", "Period drama"),
    ("magic realist", "Magic realist"), ("boxing", "Boxing"),
    ("body horror", "Body horror"),
    ("police procedural", "Police procedural"),
    ("female buddy", "Female buddy"), ("tragicomedy", "Tragicomedy"),
    ("sexploitation", "Sexploitation"),
    ("fantasy anime and manga", "Fantasy anime and manga"),
    ("dark fantasy", "Dark fantasy"),
    ("political thriller", "Political thriller"),
    ("comedy thriller", "Comedy thriller"), ("gothic", "Gothic"),
    ("silent", "Silent"), ("hood", "Hood"),
    ("adult animated", "Adult animated"), ("zombie comedy", "Zombie comedy"),
    ("screwball comedy", "Screwball comedy"), ("satanic", "Satanic"),
    ("natural horror", "Natural horror"),
    ("drama anime and manga", "Drama anime and manga"),
    ("sitcom", "Sitcom"), ("satirical", "Satirical"),
    ("gothic horror", "Gothic horror"),
    ("erotic thriller", "Erotic thriller"),
    ("blaxploitation", "Blaxploitation"),
)


def _seed_rows() -> tuple:
    """Every ``tag_def`` row the app ships, as ``open()`` writes them.

    Built rather than written out because the genre half is *derived from its
    own label* — ``slug("Film-Noir")`` is the key and ``"Film-Noir"`` is what
    ``matched_title_genre`` holds, and a hand-typed key would be one silent
    typo away from a genre nothing could ever join to.
    """
    rows = list(_SEED_APP)
    rows.extend((slug(g), g, "plain", None, SOURCE_IMDB_GENRE)
                for g in _IMDB_GENRES)
    rows.extend((name, label, "plain", None, SOURCE_SUBGENRE)
                for name, label in _SUBGENRES)
    return tuple(rows)


#: Nothing may be seeded twice under one key, and the one collision that does
#: exist — IMDb's ``Adult`` genre against the app's ``adult`` shadow — is
#: resolved above by omission rather than by whichever ``INSERT`` ran last.
assert len({r[0] for r in _seed_rows()}) == len(_seed_rows())


@dataclass(frozen=True)
class TagView:
    """One title's claims and its menu rows, as one object.

    What a page hands the highlight band, the way ``TitleDetail`` is what it
    hands it for the library's facts.  Two values rather than two callables
    because they are answered together and must not disagree: a menu row that
    is marked and a mark that is hollow would be the same file read twice.
    """

    claims: dict
    rows: tuple = ()


@dataclass(frozen=True)
class TagDef:
    """One word in the vocabulary."""

    tag_name: str
    tag_label: str
    tag_kind: str = "plain"
    shadow_column: str | None = None
    #: Defaults to ``user`` because that is what an unmigrated row is: the only
    #: tags that existed before this column were ``adult`` and whatever had
    #: been typed, and the migration names ``adult`` explicitly.
    tag_source: str = SOURCE_USER

    def is_shadow(self) -> bool:
        return self.tag_kind == "shadow"

    def is_genre(self) -> bool:
        """True for the twenty-seven words that are also ``matched_title_genre``
        values.  ``tag_label`` is then the genre **verbatim**, which is the
        whole contract the genre axis rests on."""
        return self.tag_source == SOURCE_IMDB_GENRE

    def is_structural(self) -> bool:
        """True when a claim on this word changes what a *query* returns, and
        not merely what the band draws — see ``STRUCTURAL_SOURCES``."""
        return self.tag_source in STRUCTURAL_SOURCES


class UserTags(QObject):
    """Every claim, in memory, with the file behind it.

    **The in-memory copy is the marker the disk deliberately does not have.**
    The obvious optimisation is a ``has_override`` column on ``matched_title``
    so only flagged titles consult this file; it was refused, and the reasons
    are worth keeping: Match rebuilds that file, a wrong-negative marker fails
    *silently* by letting a title the household hid come back, and
    ``library.py``'s own docstring already says not to cache anything whose
    invalidation depends on the event that module is arranged not to notice.
    A few hundred ids in a dict cost nothing and cannot go stale.
    """

    #: The tag that changed — **"" means all of them** (a reload).  One signal
    #: carrying which word moved, because the two readers want different things
    #: from it: a *shadow* tag changes what every query returns and the page
    #: must rebuild, while a plain tag changes nothing on screen but the mark.
    tags_changed = Signal(str)

    def __init__(self, path=None, parent=None):
        super().__init__(parent)
        self._path = Path(path).expanduser() if path is not None else None
        self._available = False
        self._error = ""
        #: ``media_id -> {tag_name: 0|1}``.  The whole file, and small by
        #: construction: it holds disagreements, not titles.
        self._claims: dict[str, dict[str, int]] = {}
        self._defs: dict[str, TagDef] = {}
        #: This session's last touched tag — the burst case.  Deliberately not
        #: persisted: it is about what the user is doing now, and a tagging
        #: spree that ended yesterday should not still be steering the menu.
        self._last_used = ""
        #: Which learned rows are currently shown, so ``LEARNED_MARGIN`` has
        #: an incumbent to protect.
        self._incumbents: tuple = ()
        #: Set by ``MainWindow`` to ``Library.owned_among``.  A claim outlives
        #: the title it is about, so ranking on rows would let a tag on forty
        #: deleted files out-rank one on ten present ones.  Absent (the smoke
        #: test's fixtures, a library that never opened) every claim counts,
        #: which is the honest answer when nothing can say otherwise.
        self._owned_probe = None

    # ------------------------------------------------------------------ paths
    def db_path(self) -> Path:
        if self._path is None:
            self._path = user_tag_db(create_parent=False)
        return self._path

    def set_owned_probe(self, probe):
        """``probe(ids) -> set(ids the library holds)``, or None."""
        self._owned_probe = probe

    # ------------------------------------------------------------------- open
    def open(self) -> None:
        """Create the file if it is not there, then read all of it into memory.

        Creating on open is right here and would be wrong for the library: this
        file has no other author.  Nothing else writes it, nothing rebuilds it,
        and an empty one is the correct state of a fresh install rather than a
        failure to report.
        """
        self._error = ""
        try:
            path = self.db_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            con = self._connect()
            try:
                con.executescript(_SCHEMA)
                self._migrate(con)
                if con.execute("SELECT COUNT(*) FROM tag_meta").fetchone()[0] == 0:
                    con.execute("INSERT INTO tag_meta (schema_version) VALUES (?)",
                                (SCHEMA_VERSION,))
                else:
                    con.execute("UPDATE tag_meta SET schema_version = ?",
                                (SCHEMA_VERSION,))
                for row in _seed_rows():
                    # ``OR IGNORE`` and not ``OR REPLACE``: a word the household
                    # already typed keeps the label they typed it under, even
                    # when the seed would spell it differently.  The vocabulary
                    # is offered, never imposed.
                    con.execute(
                        "INSERT OR IGNORE INTO tag_def (tag_name, tag_label,"
                        " tag_kind, shadow_column, tag_source)"
                        " VALUES (?, ?, ?, ?, ?)", row)
                self._read(con)
            finally:
                con.close()
            self._available = True
        except Exception as exc:                       # pragma: no cover
            # Same posture as ``Library.open``: the file is on somebody's disk
            # and the ways a disk can fail are not knowable from here.  An
            # unavailable tag file must not stop the app opening — every reader
            # below then answers "no claims", which is exactly what a fresh
            # install looks like.
            self._available = False
            self._error = str(exc)
        self.tags_changed.emit("")

    def _migrate(self, con) -> None:
        """Bring a schema-1 file up to 2 — one added column, backfilled.

        ``CREATE TABLE IF NOT EXISTS`` does nothing to a table that already
        exists, so a file written before ``tag_source`` existed keeps its old
        four columns and every read of the new one raises.  This is the whole
        migration and it is deliberately not a framework: one ``ALTER``, guarded
        by ``PRAGMA table_info``, and a backfill that names the only row the app
        itself put there.

        **The backfill is ``app`` for ``adult`` and ``user`` for everything
        else**, which is the honest reading of an old file: before this column
        the only tags that could exist were the seeded one and typed ones.  A
        genre the household happened to type as a plain tag — ``western`` — is
        left as ``user`` rather than promoted, because promoting it would
        silently move their word onto the genre axis and change what the rails
        contain.  The seed's ``OR IGNORE`` then leaves it exactly where it is.
        """
        have = {r["name"] for r in con.execute("PRAGMA table_info(tag_def)")}
        if "tag_source" in have:
            return
        con.execute("ALTER TABLE tag_def ADD COLUMN tag_source TEXT NOT NULL"
                    " DEFAULT '%s'" % SOURCE_USER)
        con.execute("UPDATE tag_def SET tag_source = ? WHERE tag_name = ?",
                    (SOURCE_APP, ADULT))

    def _connect(self):
        con = sqlite3.connect(self.db_path(), isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode = WAL")
        # FULL, for §17.1's reason applied to this file: nothing rebuilds a
        # claim either.  ``local_data.db`` takes NORMAL because a rescan makes
        # it again; these two files are the ones that pay for the difference.
        con.execute("PRAGMA synchronous = FULL")
        return con

    def _read(self, con) -> None:
        # Columns named rather than ``SELECT *``: this row is unpacked
        # positionally into a dataclass, so a column added to the table by a
        # later migration would shift ``tag_source`` into ``shadow_column``
        # and every genre would quietly stop being a genre.
        self._defs = {
            r["tag_name"]: TagDef(r["tag_name"], r["tag_label"],
                                  r["tag_kind"], r["shadow_column"],
                                  r["tag_source"])
            for r in con.execute(
                "SELECT tag_name, tag_label, tag_kind, shadow_column,"
                " tag_source FROM tag_def")
        }
        claims: dict[str, dict[str, int]] = {}
        for r in con.execute("SELECT media_id, tag_name, claim_value "
                             "FROM tag_claim"):
            claims.setdefault(r["media_id"], {})[r["tag_name"]] = \
                int(r["claim_value"])
        self._claims = claims

    def is_available(self) -> bool:
        return self._available

    def error(self) -> str:
        return self._error

    # ------------------------------------------------------------ the reading
    def definition(self, tag_name: str) -> TagDef | None:
        return self._defs.get(tag_name)

    def label(self, tag_name: str) -> str:
        d = self._defs.get(tag_name)
        return d.tag_label if d is not None else tag_name

    def is_shadow(self, tag_name: str) -> bool:
        d = self._defs.get(tag_name)
        return d is not None and d.is_shadow()

    def shadow_column(self, tag_name: str) -> str:
        d = self._defs.get(tag_name)
        return (d.shadow_column or "") if d is not None else ""

    def source(self, tag_name: str) -> str:
        d = self._defs.get(tag_name)
        return d.tag_source if d is not None else SOURCE_USER

    def is_structural(self, tag_name: str) -> bool:
        """Does a claim on this word change what a query returns?

        **What a page asks before deciding whether to rebuild.**  ``adult``
        moves every count and rail; so does an IMDb genre, now that the genre
        axis reads claims.  A subgenre or a typed tag moves neither, and
        rebuilding five sampled rails for one would reshuffle the page under
        the user's hand for a fact it does not show.
        """
        d = self._defs.get(tag_name)
        return d is not None and d.is_structural()

    def genre_claim_pairs(self) -> tuple:
        """Every positive claim on an IMDb genre, as ``(genre, media_id)``.

        **The whole of how a household genre reaches a query.**  The genre
        spelled the library's way — ``tag_label``, verbatim — because the other
        side of the union is ``matched_title_genre.genre`` and the two have to
        be the same string.

        Sorted, for ``claimed_ids``' reason: this is serialised into a query
        parameter and an unordered set would make the same question produce a
        different SQL text on every call.

        **Positives only, and that is the design and not an omission.**  Ian
        settled 2026-08-24 that genre is *add-only* — IMDb caps a title at
        three genres and 72% of this library is already at the cap, so the
        gesture that matters is "this is also a Western", never "this is not a
        Drama".  ``claim_value`` is still 0-or-1, so the day removal is wanted
        it is a reader here and a clause there, with no migration.
        """
        out = []
        for media_id, row in self._claims.items():
            for tag_name, value in row.items():
                if value != 1:
                    continue
                d = self._defs.get(tag_name)
                if d is not None and d.is_genre():
                    out.append((d.tag_label, media_id))
        return tuple(sorted(out))

    def claims(self, media_id: str) -> dict:
        """Every claim on one title.  A copy: callers paint from it."""
        return dict(self._claims.get(media_id, {}))

    def claim(self, media_id: str, tag_name: str):
        """``1``, ``0``, or **None** for "nothing has been said"."""
        return self._claims.get(media_id, {}).get(tag_name)

    def has_claims(self, media_id: str) -> bool:
        """What fills the Modify mark."""
        return bool(self._claims.get(media_id))

    def claimed_ids(self, tag_name: str) -> tuple:
        """Ids claimed **true** for this tag — the query's positive list."""
        return tuple(sorted(m for m, c in self._claims.items()
                            if c.get(tag_name) == 1))

    def denied_ids(self, tag_name: str) -> tuple:
        """Ids claimed **false** — the list that overrides the catalogue."""
        return tuple(sorted(m for m, c in self._claims.items()
                            if c.get(tag_name) == 0))

    def effective(self, media_id: str, tag_name: str,
                  library_value: bool = False) -> bool:
        """What the app should believe: the claim if there is one, else the
        library.  The Python half of the ``CASE`` in ``library.py``'s
        ``_WHERE``, and it must stay the same three lines — a page that
        filtered differently from the query would show a count that disagreed
        with the rails under it."""
        said = self.claim(media_id, tag_name)
        return bool(library_value) if said is None else bool(said)

    # ------------------------------------------------------------ the writing
    def set_claim(self, media_id: str, tag_name: str, value: bool,
                  library_value: bool = False) -> bool:
        """Say something about a title, or stop saying it.

        **Write when the answer differs from the library's, delete when they
        agree.**  One rule, both kinds of tag: a plain tag's library answer is
        always *no*, so unticking one deletes its row and the file never
        accumulates claims that claim nothing.  ``library_value`` is what
        ``matched_title`` says today, which only a caller holding the library
        can know — ``MainWindow`` reads it for a shadow tag and passes False
        for everything else.

        Returns True when the file changed.
        """
        if not media_id or tag_name not in self._defs:
            return False
        value = bool(value)
        agrees = value == bool(library_value)
        current = self.claim(media_id, tag_name)
        if agrees and current is None:
            return False
        if not agrees and current == int(value):
            return False
        ok = self._write(media_id, tag_name, None if agrees else int(value))
        if not ok:
            return False
        if agrees:
            row = self._claims.get(media_id)
            if row is not None:
                row.pop(tag_name, None)
                if not row:
                    self._claims.pop(media_id, None)
        else:
            self._claims.setdefault(media_id, {})[tag_name] = int(value)
        self._last_used = tag_name
        self.tags_changed.emit(tag_name)
        return True

    def create_tag(self, label: str) -> str:
        """Mint a plain tag from a typed label.  Returns its key, or "".

        An existing key wins: typing *Christmas* when ``christmas`` is already
        there is choosing it, not making a second one that means the same word
        with a different capital.
        """
        name = slug(label)
        if not name:
            return ""
        if name in self._defs:
            return name
        if not self._exec("INSERT INTO tag_def (tag_name, tag_label, tag_kind,"
                          " shadow_column, tag_source)"
                          " VALUES (?, ?, 'plain', NULL, ?)",
                          (name, label.strip(), SOURCE_USER)):
            return ""
        self._defs[name] = TagDef(name, label.strip(), "plain", None,
                                  SOURCE_USER)
        self.tags_changed.emit(name)
        return name

    def _write(self, media_id: str, tag_name: str, value) -> bool:
        if value is None:
            return self._exec("DELETE FROM tag_claim WHERE media_id = ? "
                              "AND tag_name = ?", (media_id, tag_name))
        return self._exec(
            "INSERT INTO tag_claim (media_id, tag_name, claim_value) "
            "VALUES (?, ?, ?) ON CONFLICT (media_id, tag_name) "
            "DO UPDATE SET claim_value = excluded.claim_value",
            (media_id, tag_name, value))

    def _exec(self, sql: str, args=()) -> bool:
        """One statement, one connection, and the memory copy untouched on
        failure.  §10.4's rule needs the write to have happened before anything
        repaints, so a refused write must leave the app saying the old thing
        rather than the thing it failed to record."""
        if not self._available:
            return False
        try:
            con = self._connect()
            try:
                con.execute(sql, args)
            finally:
                con.close()
            return True
        except Exception as exc:                       # pragma: no cover
            self._error = str(exc)
            return False

    # ------------------------------------------------------------ the counting
    def counts(self, exclude=()) -> dict:
        """``tag_name -> how many titles carry it``, positives only.

        A negative claim is a correction, not a use: counting it would let one
        contrarian row climb the list of what the household tags most.
        """
        owned = self._owned()
        totals: dict[str, int] = {}
        for media_id, row in self._claims.items():
            if owned is not None and media_id not in owned:
                continue
            for tag_name, value in row.items():
                if value == 1 and tag_name not in exclude:
                    totals[tag_name] = totals.get(tag_name, 0) + 1
        return totals

    def _owned(self):
        if self._owned_probe is None or not self._claims:
            return None
        try:
            return self._owned_probe(tuple(self._claims))
        except Exception:                              # pragma: no cover
            return None

    # -------------------------------------------------------------- the menu
    def menu_rows(self, media_id: str) -> list:
        """The Modify menu, in precedence order — §9.7.

        Adult is pinned to row 1 and never moves.  The two rows under it are
        filled from, in order:

        1. **Tags already set on this title.**  Non-negotiable and first,
           because a menu that can tick something it cannot untick creates
           state whose only way back is the popup.
        2. **The last tag touched this session.**  Tagging is bursty — fifteen
           titles get *christmas* in a row — and a lifetime count is far too
           slow to follow that.
        3. **The most-claimed tag after Adult**, which is the steady state.

        More… carries the overflow, so a title with four claims can always be
        reached even though the band is only tall enough for four rows.
        """
        rows = [(ADULT, self.label(ADULT))]
        on_this = [t for t in sorted(self._claims.get(media_id, {}))
                   if t != ADULT and t in self._defs]
        picks: list = []

        def take(tag_name):
            if (tag_name and tag_name != ADULT and tag_name in self._defs
                    and tag_name not in picks and len(picks) < LEARNED_ROWS):
                picks.append(tag_name)

        for tag_name in on_this:
            take(tag_name)
        take(self._last_used)
        for tag_name in self._ranked():
            take(tag_name)

        self._incumbents = tuple(picks)
        rows.extend((t, self.label(t)) for t in picks)
        hidden = len([t for t in on_this if t not in picks])
        rows.append((MORE_KEY, "More… · %d more" % hidden if hidden
                     else "More…"))
        return rows

    def _ranked(self) -> list:
        """Tags by title count, most first, with the tiebreak and the margin.

        ``+1`` for an incumbent is exactly ``LEARNED_MARGIN`` 2 expressed as a
        sort: a challenger needs *two* more titles to out-score a row already
        on screen, so nothing swaps places for a single tick.
        """
        totals = self.counts(exclude=(ADULT,))
        bonus = LEARNED_MARGIN - 1
        return [t for t, _ in sorted(
            totals.items(),
            key=lambda kv: (-(kv[1] + (bonus if kv[0] in self._incumbents
                                       else 0)), kv[0]))]

    # ------------------------------------------------------------- the popup
    def vocabulary(self, media_id: str = "", query: str = "") -> list:
        """Every tag, for the Modify popup: ``(name, label, count, claim)``.

        Marked rows first so what is already said about this title is at the
        top, then by count, then alphabetically — the same three keys the menu
        ranks on, because two surfaces that ordered the same words differently
        would read as two vocabularies.
        """
        counts = self.counts()
        here = self._claims.get(media_id, {})
        needle = query.strip().lower()
        out = []
        for name, d in self._defs.items():
            if needle and needle not in d.tag_label.lower() \
                    and needle not in name:
                continue
            out.append((name, d.tag_label, counts.get(name, 0),
                        here.get(name)))
        out.sort(key=lambda row: (0 if row[3] is not None else 1,
                                  -row[2], row[1].lower()))
        return out
