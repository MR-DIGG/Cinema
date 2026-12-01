"""Filename and folder path -> a guess at what the file is.

This is where matching lives or dies, so the rules are written down rather
than left in the regexes.

**Cut at the first junk token.**  Release names put the title first and then a
run of technical tags -- resolution, source, codec, audio, group.  The title is
everything before the first tag that could not be part of a title.  That single
rule handles the overwhelming majority of real names without a per-format
parser.

**Parse the folder and the filename separately, then prefer the one with a
year.**  ``Movies/The Matrix (1999)/The.Matrix.1999.1080p.BluRay.x264-GRP.mkv``
gives a far cleaner guess from the folder than from the file, and the reverse
is true for a flat folder of files.  Whichever candidate carries a year is
almost always the tidier one.

**Everything here is a guess and is labelled as one.**  Nothing in this module
decides anything; ``resolve.py`` scores the guess against the catalogue and is
free to reject it.
"""

from __future__ import annotations

import dataclasses
import os
import re
import unicodedata
from dataclasses import dataclass

#: Tokens that cannot be part of a title.  The first one seen ends the title.
#: Lower-case; matching is case-insensitive.
JUNK_TOKENS = frozenset("""
2160p 1080p 720p 480p 576p 4k uhd fhd hd sd hdrip
bluray blu-ray bdrip brrip bdremux remux webrip web-dl webdl web hdtv pdtv
dvdrip dvd dvdscr r5 ts tc cam telesync telecine screener workprint
x264 x265 h264 h265 h.264 h.265 hevc avc av1 xvid divx vp9 mpeg2
10bit 8bit 12bit hi10p hdr hdr10 hdr10plus dv dovi sdr hlg
aac ac3 eac3 dd dd5 ddp dts dtshd truehd atmos flac mp3 opus lpcm pcm
2ch 6ch 8ch 5 7 aac2 ddp5 dts-hd
proper repack rerip internal limited unrated uncut extended theatrical
remastered restored imax directors director's dc se collectors anniversary
multi dual dubbed subbed subs sub esub msub nf amzn hulu dsnp hmax atvp
ita eng jpn fre ger spa rus kor chi vostfr
complete season
""".split())

#: Junk tokens that are also real title words: *Da 5 Bloods*, *Furious 7*,
#: *Happiest Season*, *Body Cam*, *The Darjeeling Limited*, *Charlotte's Web*,
#: *Harry Potter 20th Anniversary*.  Inside the terminal ``<separator> YEAR``
#: branch of ``_candidate_from_stem`` the person naming the file has already
#: said where the title ends, so these stop cutting there -- and ONLY there.
#: Everywhere else they stay junk, because a release-style folder like
#: ``The Boys Season 1 (1080p x265 q22 FS93 Joy)`` must still yield
#: "The Boys".  ``extended`` stays hard on purpose: once the year is read
#: first, ``Donnie Darko (Extended) · 2001`` comes out right anyway, so
#: softening it buys nothing and costs coverage elsewhere.
JUNK_SOFT = frozenset({"5", "7", "season", "web", "cam",
                       "limited", "anniversary", "complete"})
JUNK_HARD = JUNK_TOKENS - JUNK_SOFT

#: A separator standing alone as its own token, as in ``Title · YEAR``.
_SEPARATORS = frozenset({"·", "-", "–", "—", "|"})

#: What a finished title may not begin or end with.  **`·` is in here and its
#: absence was a real bug**: `The X-Files · 1993 - Extras` walked to
#: `"The X-Files ·"` and `Sword Art Online - Alicization · 2018 - Season 01` to
#: `"Sword Art Online - Alicization ·"`, and a normalised title carrying a
#: trailing separator missed the index outright -- which is how a series whose
#: name IMDb holds verbatim as an aka came back `no_candidate` at score 0.0.
_TITLE_EDGE = " ._-" + "".join(_SEPARATORS)

#: A token that is only junk when it is not the whole title.  "Up" is a film;
#: "up" inside "Up.2009.1080p" is still the title.  These are handled by
#: position rather than by membership.
# **Bounded at 2029 on purpose.**  An unbounded "four digits starting 19 or 20"
# eats the 2049 in *Blade Runner 2049* and calls it the release year, which
# then scores the real film as a thirty-year year mismatch.  Nothing has been
# released in 2049; a token that far ahead is part of the title.  The lower
# bound is film history rather than arithmetic.
_YEAR_RE = re.compile(r"^\(?(1[89][0-9]{2}|20[0-2][0-9])\)?$")
_GROUP_TAIL_RE = re.compile(r"[-–]\s*[A-Za-z0-9_]{2,20}$")
_BRACKET_RE = re.compile(r"[\[\{（【][^\]\}）】]*[\]\}）】]")

#: Season/episode forms, most specific first.  Order matters: ``S01E02`` must
#: be tried before the bare ``1x02``, and both before the date form.
#: **Four digits for the episode, not three, and that was measured.**  The
#: three-digit cap silently truncated: `S24E1158` was read as episode 115 and
#: the trailing 8 dropped, on 282 files in the live library -- every Pokémon
#: season 22-25 and every One Piece season 20 file, all of which number their
#: episodes absolutely inside a fan-numbered season.  The failure was invisible
#: because a truncated number is still a plausible one.  Seasons stay at two
#: digits: nothing has a three-digit season, and widening that WOULD start
#: eating episode digits in `S01E1234`.
_EPISODE_PATTERNS = (
    re.compile(r"[sS](\d{1,2})[\s._-]*[eE](\d{1,4})"),
    re.compile(r"(?<![a-zA-Z0-9])(\d{1,2})[xX](\d{1,4})(?![a-zA-Z0-9])"),
    re.compile(r"[sS]eason[\s._-]*(\d{1,2}).{0,12}?[eE]pisode[\s._-]*(\d{1,4})"),
)
#: A folder that declares a season number.  **Anchored at neither end, and
#: that is the whole change.**  The old pattern was `^(?:season|series|s)…$`,
#: which required the folder to BEGIN with the season word and END right after
#: the digits.  It fired on 1,204 of 14,471 television files -- 8% -- because
#: neither of the library's two conventions puts the word at either end:
#: `Breaking Bad · 2008 - Season 05` fails the `^`, `Season 20 - Wano Country`
#: fails the `$`, and `s2-) Sailor Moon R` fails both.  Un-anchored it fires on
#: 11,967.
#:
#: Two guards replace the anchors, and both are load-bearing:
#:
#: `(?:^|[\s._-])` -- the season word must start the folder or follow a
#: separator, so the `s` inside *Ulysses*, *Species* and *Ocean's* cannot fire.
#:
#: `(?![\d])` -- no digit may follow, so `S01` in `SPY.x.FAMILY.S01E01-E12`
#: reads as season 1 rather than as season 1 with the episode eaten.
_SEASON_FOLDER_RE = re.compile(
    r"(?:^|[\s._-])(?:season|series|s)[\s._-]*(\d{1,2})(?![\d])", re.I)
#: Anime-style absolute numbering: "Show Name - 07 [1080p]".  Four digits,
#: like the episode cap (§11.4.13.1): `Pokemon - 1171 - The Spectral
#: Express` sits in the twenty-fifth season folder and lost its number at
#: three.  A `p` may not follow, or `(English Dub - 720p)` is episode 720 --
#: which it was, on every Marvel Anime file.
_ABSOLUTE_RE = re.compile(r"[\s._-]-[\s._-](\d{1,4})(?![\dpP])")
_PART_RE = re.compile(r"(?:^|[\s._-])(?:cd|disc|disk|part|pt)[\s._-]*(\d)(?![\d])", re.I)

#: Filenames that are never the main feature.
_SAMPLE_RE = re.compile(r"(?:^|[\s._-])sample(?:$|[\s._-])", re.I)
#: Folder names that mean "not an episode".  Matched exactly OR as a decorated
#: suffix (see `_is_extras_folder_name`), because the live library decorates
#: nearly all of them: `The X-Files · 1993 - Extras`, `Mad Men · 2007 - Extras`.
#: Exact matching alone recognised 112 of 482 such files.
#:
#: The creditless-opening names are here because that is what the anime root
#: calls them -- `Naruto Shippuden/NC/NCED`, `Trigun/NCOP & NCED` -- and 439
#: files sat under a folder like this while counting as episodes.
_EXTRA_FOLDERS = frozenset({
    "extras", "featurettes", "behind the scenes", "deleted scenes",
    "interviews", "trailers", "specials", "other", "bonus",
    "nc", "ncop", "nced", "ncops", "nceds", "ncop & nced", "creditless",
    "promos", "previews", "omake", "shorts",
})

_ROMAN = {
    "i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8,
    "ix": 9, "x": 10, "xi": 11, "xii": 12, "xiii": 13, "xiv": 14, "xv": 15,
    "xvi": 16, "xvii": 17, "xviii": 18, "xix": 19, "xx": 20,
}
_ARTICLES = ("the ", "a ", "an ")


@dataclass
class Guess:
    """What a path looks like it is.  Every field may be wrong."""
    title: str = ""
    norm_title: str = ""
    year: int | None = None
    #: ``"tv"`` when an episode pattern or season folder fired -- evidence.
    #: ``None`` means the parser found no evidence either way.  Nothing here
    #: ever produces evidence *for* a movie, so there is no "movie" value:
    #: the scorer treats ``None`` as a prior, not a signal, and must never
    #: let it veto (see resolve.py's headroom invariant).
    kind: str | None = None          # "tv" | None
    season: int | None = None
    episode: int | None = None
    absolute_episode: int | None = None
    part: int | None = None
    role: str = "main"               # main | extra | sample | episode
    source: str = "file"             # which candidate won: file | folder
    #: Which interpretation in ``readings()`` produced this guess (1 = the
    #: primary, i.e. what ``parse_path`` returns).  Logged when a fallback
    #: reading places a file; never written to the library.
    reading_no: int = 1
    #: What the FOLDER says, which no single path can (folder_pass.py).  Both
    #: are ``None`` on every reading ``readings()`` itself produces; only the
    #: folder pass fills them, and only on the readings it appends.
    #:
    #: ``run_size``: how many siblings share the numbered template this title
    #: was read from.  Set on the shared-prefix reading alone -- it is the
    #: prefix the run vouches for, not the folder's name -- and it is what
    #: lets the scorer treat *Outlaw Star* (26 files numbered 01-26) as a
    #: series name rather than as one more yearless string like *Extras*.
    run_size: int | None = None
    #: ``run_extent``: the highest number in that run.  A folder numbered to
    #: 291 says every file in it belongs to a series with at least 291
    #: episodes, which is the one fact that separates IMDb's two *Dragon
    #: Ball Z* rows (291 and 277).
    run_extent: int | None = None

    def is_usable(self) -> bool:
        return bool(self.norm_title)


# ------------------------------------------------------------- normalisation

#: Bumped whenever ``normalise()`` changes behaviour.  ``index.is_current()``
#: keys on the catalogue's build stamp and cannot see a code change on its
#: own, so the version is stamped into ``mindex_meta`` at build time and
#: checked on reuse.  Without it, the day ``normalise()`` changes, an existing
#: index is silently reused and the two sides of every comparison diverge --
#: exactly the failure the docstring below warns about.
NORMALISE_VERSION = "1"


def normalise(text: str, strip_article: bool = True) -> str:
    """The lookup key: comparable across punctuation, accents and numerals.

    Applied identically to the catalogue side in ``index.py``.  If the two ever
    diverge, every exact match silently becomes a fuzzy one, so they are
    deliberately the same function rather than two similar ones.

    Roman numerals are folded to digits because *Rocky II* and *Rocky 2* are
    the same film and release names disagree about which to use.
    """
    return " ".join(str(_ROMAN[w]) if w in _ROMAN else w
                    for w in normalise_words(text, strip_article=strip_article))


def normalise_words(text: str, strip_article: bool = True) -> list:
    """``normalise`` up to but NOT including the roman-numeral fold.

    ``strip_article=False`` keeps a leading ``the``/``a``/``an``.  **Match must
    never pass it**: dropping the article is how a release called
    ``The.Matrix.1999`` matches a catalogue row called ``Matrix``.  Search
    passes it, and stores BOTH forms, for a reason Match does not have -- a
    person types a title from the front, so ``the c`` has to be able to mean
    *The Cameraman* while it is still three letters short of it.  Without the
    unstripped form that query normalises to ``c``, falls under
    ``SUGGEST_MIN_CHARS``, and the panel goes blank in the middle of a word.

    Split out for ``search_names.collapse_initials``, which needs the letters
    while they are still letters.  ``F.I.X.`` reaches the fold as ``f i x`` and
    leaves it as ``f 1 10``, because I and X are roman numerals -- so an
    initialism cannot be rebuilt from ``normalise``'s output, and a caller that
    tried would be joining digits.

    **This is a split, not a second normaliser.**  ``normalise`` is now the fold
    applied to this, so the two cannot drift; if they ever have to, the one that
    Match compares filenames with is ``normalise`` and this one follows it.
    """
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower()
    text = text.replace("&", " and ").replace("+", " and ")
    text = re.sub(r"['’]", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()

    if not text:
        return []

    if strip_article:
        for article in _ARTICLES:
            if text.startswith(article):
                text = text[len(article):]
                break

    return text.split()


def _tokenise(stem: str) -> list[str]:
    stem = _BRACKET_RE.sub(" ", stem)
    return [t for t in re.split(r"[\s._]+", stem) if t]


def _strip_group_tail(stem: str) -> str:
    """Drop a trailing ``-GROUP``.

    Only when a junk token has already been seen, which the caller guarantees
    by calling this on the *remainder*.  Otherwise ``Spider-Man`` loses its
    second half.
    """
    return _GROUP_TAIL_RE.sub("", stem).strip(" .-_")


def _candidate_from_stem(stem: str) -> tuple[str, int | None]:
    """``(title, year)`` from one path component, applying the cut rule."""
    tokens = _tokenise(stem)
    title_tokens: list[str] = []
    year: int | None = None

    # The house convention: a deliberate trailing ``<separator> YEAR`` field,
    # read BEFORE the walk below can steal a year out of the title or cut the
    # title at a soft junk token.  ``Godzilla 2000 · 1999`` is Godzilla 2000
    # released in 1999; ``Da 5 Bloods · 2020`` keeps its 5.  Neither the
    # first-year rule nor the trailing-year fallback may run after this --
    # having read 1999 off the end, the 2000 belongs in the title.
    if len(tokens) >= 3 and tokens[-2] in _SEPARATORS:
        m = _YEAR_RE.match(tokens[-1])
        if m:
            year = int(m.group(1))
            body = tokens[:-2]
            for token in body:
                if token.strip("()[]{}").lower() in JUNK_HARD and title_tokens:
                    break
                title_tokens.append(token)
            title = " ".join(title_tokens)
            if len(title_tokens) < len(body):
                title = _strip_group_tail(title)
            return title.strip(_TITLE_EDGE), year

    for token in tokens:
        bare = token.strip("()[]{}").lower()
        m = _YEAR_RE.match(token)
        if m and title_tokens:
            # A year ends the title, but only once something is in front of it
            # -- "2012" and "1917" are films.
            year = int(m.group(1))
            break
        if bare in JUNK_TOKENS and title_tokens:
            break
        title_tokens.append(token)

    title = " ".join(title_tokens)
    title = _strip_group_tail(title) if len(title_tokens) < len(tokens) else title
    title = title.strip(_TITLE_EDGE)

    if year is None:
        # A year may still sit inside a title we did not cut, e.g. "Blade
        # Runner 2049" -- do not steal it, only take one that trails.
        trailing = re.search(r"[\s._(-](1[89][0-9]{2}|20[0-2][0-9])\)?$", title)
        if trailing:
            year = int(trailing.group(1))
            title = title[: trailing.start()].strip(" .-_")

    return title, year


def guess_from_name(name: str, kind: str | None = None) -> Guess:
    """One name -- a folder, or a title somebody typed -- read as a `Guess`.

    ``parse_path`` reads a *path*: it consults the parent folder, looks for
    episode numbers, decides a role.  A folder being pinned as a whole, and a
    title typed into a search field, are neither of those -- there is one
    string and no file under it -- but they must be read by the same cut rule
    as everything else, or ``Alien³ · 1992`` gives up its year on disk and not
    in the search box.  So this is `_candidate_from_stem` with a `Guess` around
    it, and it exists to keep that private function private: Window 8 reaching
    into an underscore was the alternative.
    """
    title, year = _candidate_from_stem(str(name or ""))
    return Guess(title=title, norm_title=normalise(title), year=year,
                 kind=kind, source="folder")


def _episode_numbers(text: str) -> tuple[int | None, int | None]:
    """``(season, episode)`` from the first pattern that fires, or ``(None, None)``.

    **The bare ``NxNN`` form may not start the name.**  It is the only pattern
    with no letter to anchor it, so a title that is literally two numbers
    around an x -- *10x10* (2018) -- parses as season 10 episode 10 and then
    scores its own film at ``P_KIND_CONTRADICTED``.  Requiring something in
    front costs real episodes nothing: ``Show 1x02`` always has the show first.
    """
    for index, pattern in enumerate(_EPISODE_PATTERNS):
        m = pattern.search(text)
        if m:
            if index == 1 and not text[:m.start()].strip(" ._-"):
                continue
            return int(m.group(1)), int(m.group(2))
    return None, None


def parse_path(rel_path: str) -> Guess:
    """Turn a root-relative path into a guess.

    ``rel_path`` uses forward slashes, as ``local_file.rel_path`` stores them.
    """
    parts = [p for p in rel_path.split("/") if p]
    if not parts:
        return Guess()

    filename = parts[-1]
    folders = parts[:-1]
    stem = os.path.splitext(filename)[0]

    guess = Guess()

    if _SAMPLE_RE.search(stem):
        guess.role = "sample"
    elif any(_is_extras_folder_name(f) for f in folders):
        # **Decorated names count, and this DOES feed `role`.**  It used to be
        # exact-equality against `_EXTRA_FOLDERS`, which is why 439 files under
        # `The X-Files · 1993 - Extras` and `Naruto Shippuden/NC/NCED` were
        # matched as episodes.  Two bogus titles in the live library came from
        # it: tt11301442 "Grimm" (a 2010 film) holding 14 behind-the-scenes
        # clips, and tt29351305 "Season" holding a Lucifer gag reel.
        #
        # The consequence is deliberate and worth naming: `role` feeds
        # `copy_count` and `episode_count` in `write.py`, so a series' episode
        # count drops by however many extras it was miscounting.  That is the
        # correction, not a side effect.
        guess.role = "extra"

    # --- episode detection decides movie vs tv -----------------------------
    season, episode = _episode_numbers(stem)
    season_folder = None
    for folder in reversed(folders):
        m = _SEASON_FOLDER_RE.search(folder.strip())
        if m:
            season_folder = int(m.group(1))
            break

    if season is not None:
        guess.kind, guess.season, guess.episode = "tv", season, episode
    elif season_folder is not None:
        guess.kind, guess.season = "tv", season_folder
        _, ep_only = _episode_numbers(f"S{season_folder:02d}E00" + stem)
        m = re.search(r"(?<![a-zA-Z0-9])[eE](\d{1,4})(?![a-zA-Z0-9])", stem)
        if m:
            guess.episode = int(m.group(1))
        else:
            m = _ABSOLUTE_RE.search(stem)
            if m:
                guess.absolute_episode = int(m.group(1))
    else:
        m = _ABSOLUTE_RE.search(stem)
        if m and folders:
            # "Show Name - 07 [1080p].mkv" inside a series folder.  Recorded as
            # absolute numbering: the file still attaches to the series, it
            # just cannot say which episode without a mapping nobody publishes.
            guess.kind = "tv"
            guess.absolute_episode = int(m.group(1))

    part = _PART_RE.search(stem)
    if part:
        guess.part = int(part.group(1))

    if guess.role == "main" and guess.kind == "tv":
        guess.role = "episode"

    # --- title and year ----------------------------------------------------
    file_title, file_year = _candidate_from_stem(stem)

    folder_title, folder_year = "", None
    if folders:
        # For TV, the series name is the folder above "Season N".  For films it
        # is the immediate parent.  Walking up past a season folder is the
        # difference between matching "Breaking Bad" and matching "Season 2".
        containing = folders[-1]
        marker = _SEASON_FOLDER_RE.search(containing.strip())
        if marker:
            # **The season folder often IS the series name plus a marker**, and
            # walking up from it then throws that name away for whatever the
            # parent happens to be called.  `Shows/Fargo Season 2/` walked up to
            # *Shows*; `The Adventures of Tin Tin/The.Adventures.of.Tintin.S01/`
            # walked up to the folder above.  So: take what stands in front of
            # the marker first, and only walk up when nothing does --
            # `Season 01`, `s2-) Sailor Moon R`, `Season 20 - Wano Country`,
            # where the marker starts the name and the series is genuinely one
            # level up.
            ahead = containing.strip()[:marker.start()].strip(_TITLE_EDGE)
            if ahead:
                containing = ahead
            elif len(folders) >= 2:
                containing = folders[-2]
        folder_title, folder_year = _candidate_from_stem(containing)

    if guess.kind == "tv" and folder_title:
        # The filename of an episode is mostly episode metadata; the folder is
        # the series.  Trust it unless there is nothing there.
        guess.title, guess.year, guess.source = folder_title, folder_year, "folder"
    elif folder_year is not None and file_year is None and folder_title:
        guess.title, guess.year, guess.source = folder_title, folder_year, "folder"
    elif file_title:
        guess.title, guess.year, guess.source = file_title, file_year, "file"
    elif folder_title:
        guess.title, guess.year, guess.source = folder_title, folder_year, "folder"

    if guess.year is None and folder_year is not None:
        guess.year = folder_year

    # A title that is only the episode marker means the filename carried
    # nothing useful; fall back to the folder rather than matching "e07".
    guess.norm_title = normalise(guess.title)
    if guess.norm_title in ("", "e", "ep") and folder_title:
        guess.title = folder_title
        guess.year = guess.year or folder_year
        guess.source = "folder"
        guess.norm_title = normalise(guess.title)

    return guess


# ------------------------------------------------------- fallback readings

#: A season marker trailing a *title* ("The Adventures of Tintin S01",
#: "Some Show Season 2") -- distinct from _SEASON_FOLDER_RE, which only
#: matches a component that is *nothing but* the marker.
_TRAILING_SEASON_RE = re.compile(
    r"^(.*?)[\s._-]+(?:season|series|s)[\s._-]*(\d{1,2})$", re.I)


def _is_extras_folder_name(name: str) -> bool:
    """An extras folder, exact ("Featurettes") or decorated
    ("Mad Men · 2007 - Extras", "The X-Files · 1993 - Extras").

    Gates the top-level-folder reading in ``readings()`` **and** decides
    ``guess.role`` in ``parse_path``.  It did only the first until 2026-08-28,
    on the grounds that moving ``role`` moves ``copy_count`` and
    ``episode_count``; that is still true and is now the point.
    """
    low = name.strip().lower()
    if low in _EXTRA_FOLDERS:
        return True
    return any(low.endswith(" " + w) or low.endswith("-" + w)
               for w in _EXTRA_FOLDERS)


def readings(rel_path: str) -> list[Guess]:
    """Every plausible interpretation of a path, primary first.

    ``readings(p)[0]`` is exactly ``parse_path(p)``, so callers that want one
    guess are unchanged.  The others exist because the parser's preference
    between the interpretations a path contains is a heuristic that is right
    most of the time rather than always; when the preferred reading fails to
    match, the rest are still sitting there unused.  ``worker.stage_match``
    consults them only after the primary has already failed, so no file the
    primary places can change -- and a ``below_margin`` failure on any reading
    halts the whole chain there (see ``worker.decide_readings``).

    Ordered by how much file-specific information each reading uses:

        1  the primary -- ``parse_path`` unchanged
        2  a trailing season marker stripped from the title; the marker IS
           the evidence, so it also sets ``kind="tv"`` and the season
        3  the filename cut at its SxxExx marker, for when the folder is
           worse than the file ("Cowboy Bebop Remake", a folder year the
           filename contradicts)
        4  the top-level folder -- GATED, because ungated it is folder
           voting: a film archive organised as ``Horror/Some Film · 1999/``
           would score files against the film *Horror*.  It fires only when
           the surrounding shape already says television: the containing
           folder is a season folder or an extras-shaped one, or the file
           itself parsed as TV.

    De-duplicated on ``(norm_title, year, kind)`` -- the full set of guess
    fields the scorer reads.  De-duplicating on the title alone would drop a
    fallback whose only correction is the year (``Hazbin Hotel · 2024`` whose
    files say 2019, the IMDb year), which is precisely the case reading 3
    exists for.
    """
    primary = parse_path(rel_path)
    out = [primary]
    seen = {(primary.norm_title, primary.year, primary.kind)}

    parts = [p for p in rel_path.split("/") if p]
    folders = parts[:-1]
    stem = os.path.splitext(parts[-1])[0] if parts else ""

    def add(guess: Guess, reading_no: int) -> None:
        guess.reading_no = reading_no
        guess.norm_title = normalise(guess.title)
        key = (guess.norm_title, guess.year, guess.kind)
        if guess.norm_title and key not in seen:
            seen.add(key)
            out.append(guess)

    # -- reading 2: strip a trailing season marker off the title ------------
    m = _TRAILING_SEASON_RE.match(primary.title.strip(" .-_"))
    if m and m.group(1).strip(" .-_"):
        g = dataclasses.replace(primary)
        g.title = m.group(1).strip(" .-_")
        g.kind = "tv"
        g.season = int(m.group(2))
        add(g, 2)

    # -- reading 3: the filename cut at its episode marker ------------------
    for pattern in _EPISODE_PATTERNS[:2]:
        mm = pattern.search(stem)
        if mm:
            if mm.start() > 0:
                title, year = _candidate_from_stem(stem[:mm.start()])
                if title:
                    add(Guess(title=title, year=year, kind="tv",
                              season=int(mm.group(1)),
                              episode=int(mm.group(2)),
                              role="episode", source="file"), 3)
            break

    # -- reading 4: the top-level folder, gated -----------------------------
    if folders:
        containing = folders[-1].strip()
        gate = (primary.kind == "tv"
                or _SEASON_FOLDER_RE.search(containing)
                or _is_extras_folder_name(containing))
        if gate and normalise(folders[0]) != primary.norm_title:
            title, year = _candidate_from_stem(folders[0])
            if title:
                # kind="tv" here is the gate speaking: this reading only runs
                # where the folder shape already says television, and the tv
                # claim is what lets a same-named film contradict it at
                # P_KIND_CONTRADICTED rather than be hijacked by it.
                # The bare number travels too: `[drgn] Sailor Moon R - 05`
                # reads as an absolute 5 in the primary, and the top-level
                # folder reading is the one that wins for it -- dropping the
                # number here is how 154 episodes carried a season and no
                # number (worker.numbered_by_run is what turns it into one).
                add(Guess(title=title, year=year, kind="tv",
                          season=primary.season, episode=primary.episode,
                          absolute_episode=primary.absolute_episode,
                          role=primary.role, source="folder"), 4)

    return out
