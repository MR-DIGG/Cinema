"""One more try at the files Match has already given up on.

The ordinary pass reads ONE title out of a name and asks the catalogue about
it.  When the reading is wrong -- an order number in front (``01 Alien``), a
tail cut as if it were a release group (``Alien - Covenant``), a number taken
for an audio tag (``Furious 7``) -- the right answer is in the name and is
never asked for.  This module asks about **every run of words in the name** and
lets the catalogue say which of them is a title.

**That is a much looser question, so it needs much harder evidence.**  A run
of words is accepted only when the year AND the running time agree with it.
It is refused when a longer run is also a title of that year with the wrong
length (the short one is then probably a piece of the long one), and when two
titles fit equally well.  Nothing here lowers a bar in `resolve.py`.

**It is only ever given parked files.**  A file the scorer placed never
reaches it, so it cannot move one.

Television is asked about a folder at a time, because an episode's own name
says little and its length proves nothing.  There the name has to start the
folder's name, and the series has to be able to hold the episodes in it.

Measured on the live library: docs/LAYOUT.md §11.4.13.11.
"""

from __future__ import annotations

import collections
import dataclasses
import re

from . import resolve
from .parse import (_BRACKET_RE, _EPISODE_PATTERNS, _ROMAN, _SEASON_FOLDER_RE,
                    Guess, JUNK_HARD, normalise_words)

#: Names longer than this are mostly release tags; runs longer than this are
#: not titles.
MAX_WORDS = 22
MAX_RUN = 14
#: How far a film's length may be from the catalogue's: a twentieth of it,
#: between one minute and three.  Three minutes either way is nothing to a
#: feature and half of a six-minute short.
LENGTH_TOLERANCE = 3.0
LENGTH_TOLERANCE_MIN = 1.0
LENGTH_SHARE = 0.05
#: With no year in the name there is less to agree with, so more is asked of
#: the words and the length, and nothing short is considered at all.
YEARLESS_WORDS = 3
YEARLESS_TOLERANCE = 2.0
YEARLESS_MINUTES = 40
#: A longer cut may run this much over, when the name says it is one.
EXTENDED_MINUTES = 40.0
EXTENDED_SHARE = 0.36
EXTENDED_UNDER = 12.0
#: A longer title nobody has voted for does not silence a shorter one.
KNOWN_VOTES = 5
#: Two titles that agree on everything: take one only when it is this many
#: times better known.  The same figure refuses a fit when a namesake this much
#: better known does NOT fit: the file is then more likely an odd copy of the
#: famous one than a good copy of the obscure one.
DOMINANCE = 20
#: Fewer episode files than this is not a series folder.
MIN_EPISODES = 3

_YEAR_RE = re.compile(r"(?<!\d)(1[89]\d\d|20[0-2]\d)(?!\d)(?!\s?[pPxX]\d?)")
_EXTENDED_RE = re.compile(
    r"extended|director.?s.cut|special.edition|unrated|uncut|rogue.cut|"
    r"super.duper|final.cut|ultimate|redux|theatrical|remaster", re.I)
#: ``(01-06)`` in a folder name is which episodes it holds.
_RANGE_RE = re.compile(r"\(\s*\d{1,4}\s*[-–~]\s*\d{1,4}\s*\)")
_ARTICLES = ("the", "a", "an")


def _words(text: str) -> list:
    """The catalogue key's words, leading article kept."""
    return [str(_ROMAN.get(w, w))
            for w in normalise_words(text, strip_article=False)]


def _key(words: list) -> str:
    """Words as `parse.normalise` would have left them."""
    return " ".join(words[1:] if words and words[0] in _ARTICLES else words)


def _clear_winner(ranked: list):
    """The first ``(tconst, rank, votes)``, unless the second ties with it."""
    if not ranked:
        return None
    first = ranked[0]
    if len(ranked) > 1:
        second = ranked[1]
        if (first[1] == second[1]
                and first[2] < DOMINANCE * max(second[2], 1)):
            return None
    return first[0]


# ------------------------------------------------------------------- films

def film(name: str, duration_s, titles_named) -> str | None:
    """The film this name and length can only be, or ``None``.

    ``titles_named`` is `index.Lookup.titles_named`.
    """
    if not duration_s:
        return None
    minutes = duration_s / 60.0
    years = {int(y) for y in _YEAR_RE.findall(name)}
    longer_cut = bool(_EXTENDED_RE.search(name))
    words = _words(name)[:MAX_WORDS]

    best: dict = {}
    longest = 0         # the longest run that is a known title of this year
    misfits = []        # (run size, votes) of titles whose length is wrong
    asked = set()
    for start in range(len(words)):
        for end in range(start + 1, min(len(words), start + MAX_RUN) + 1):
            key = _key(words[start:end])
            if not key or key in asked:
                continue
            asked.add(key)
            size = key.count(" ") + 1
            if not years and size < YEARLESS_WORDS:
                continue
            for row in titles_named(key):
                year, runtime = row["year"], row["runtime_min"]
                if not year:
                    continue
                votes = int(row["imdb_votes"] or 0)
                if row["media_kind"] != "movie":
                    last = int(row["end_year"] or year)
                    if not years or any(int(year) <= y <= last for y in years):
                        misfits.append((size, votes))
                    continue
                off = min((abs(int(year) - y) for y in years), default=0)
                if off == 0 and votes >= KNOWN_VOTES:
                    longest = max(longest, size)
                if off == 0:
                    misfits.append((size, votes))   # taken back if it fits
                if not runtime:
                    continue
                over = minutes - runtime
                near = min(LENGTH_TOLERANCE,
                           max(LENGTH_TOLERANCE_MIN, runtime * LENGTH_SHARE))
                if years:
                    # One year out is a festival date; one WORD and one year
                    # out is a coincidence.  And a name that is only its year
                    # ("2012") has not been given a title at all.
                    if off > 1 or (off == 1 and size < 2):
                        continue
                    if size == 1 and key.isdigit() and years == {int(key)}:
                        continue
                    fits = (abs(over) <= near
                            or (longer_cut and -EXTENDED_UNDER <= over
                                <= max(EXTENDED_MINUTES,
                                       runtime * EXTENDED_SHARE)))
                else:
                    fits = (runtime >= YEARLESS_MINUTES
                            and abs(over) <= YEARLESS_TOLERANCE)
                if not fits:
                    continue
                if off == 0:
                    misfits.pop()
                rank = (size, -off)
                held = best.get(row["tconst"])
                if held is None or rank > held[0]:
                    best[row["tconst"]] = (rank, votes)

    ranked = sorted(((t, r, v) for t, (r, v) in best.items()),
                    key=lambda x: (x[1], x[2]), reverse=True)
    if not ranked or ranked[0][1][0] < longest:
        return None
    (size, _off), votes = ranked[0][1], ranked[0][2]
    if any(s >= size and v >= DOMINANCE * max(votes, 1) for s, v in misfits):
        return None
    return _clear_winner(ranked)


# ---------------------------------------------------------------- television

def series(folder: str, highest: int, titles_named, seasons_for):
    """``(tconst, season)`` for a folder of episodes, or ``None``.

    ``highest`` is the largest episode number in the folder.  The season is
    the one the folder states, ``None`` when it states none.

    **``S06`` is also tried as ``Part 6``**, and only when the plain name is
    not a series with a season 6: *Lupin III S06* is a series of its own in
    the catalogue, called *Lupin the 3rd Part 6*.
    """
    years = {int(y) for y in _YEAR_RE.findall(folder)}
    text = _RANGE_RE.sub(" ", _BRACKET_RE.sub(
        lambda m: m.group(0) if _RANGE_RE.fullmatch(m.group(0)) else " ",
        folder))
    season = None
    marker = _SEASON_FOLDER_RE.search(text)
    if marker:
        season = int(marker.group(1))
        text = text[:marker.start()]
    words = []
    for word in _words(_YEAR_RE.sub(" ", text)):
        if word in JUNK_HARD and words:
            break
        words.append(word)
    if not words:
        return None

    def fits(size: int, key: str, season):
        found: dict = {}
        known = False
        for row in titles_named(key):
            if row["media_kind"] != "tv":
                continue
            votes = int(row["imdb_votes"] or 0)
            known = known or votes >= KNOWN_VOTES
            start, end = row["year"], row["end_year"] or row["year"]
            if years and not (start and any(start <= y <= end for y in years)):
                continue
            # Part of the folder's name is enough only when the year vouches.
            if not years and size < len(words):
                continue
            seasons = seasons_for(row["tconst"])
            # No opinion is a pass in `can_hold`; here it is a refusal,
            # because this is the only thing standing in for a length.
            if not seasons or not resolve.can_hold(
                    seasons, Guess(kind="tv", season=season,
                                           episode=highest)):
                continue
            found[row["tconst"]] = votes
        return sorted(((t, 0, v) for t, v in found.items()),
                      key=lambda x: x[2], reverse=True), known

    for size in range(len(words), 0, -1):
        ranked, known = fits(size, _key(words[:size]), season)
        if ranked:
            winner = _clear_winner(ranked)
            return (winner, season) if winner else None
        if known:
            # A real series of this name that does not fit.  A shorter piece
            # of the name is then a different series: *Pokémon Chronicles* is
            # not *Pokémon*.
            break
    if season:
        ranked, _known = fits(len(words),
                              _key(words + ["part", str(season)]), None)
        winner = _clear_winner(ranked)
        if winner:
            held = seasons_for(winner)
            if season not in held:
                season = next(iter(held)) if len(held) == 1 else None
            return winner, season
    return None


def _episode_of(readings: list):
    """``(season, number)`` a file states, from whichever reading states it."""
    for r in readings:
        if r.episode is not None:
            return r.season, int(r.episode)
    for r in readings:
        if r.absolute_episode is not None:
            return r.season, int(r.absolute_episode)
    return None, None


# ------------------------------------------------------------------ the pass

def look(parked: list, files: dict, guesses: dict, lookup,
         check=lambda: None) -> dict:
    """``{file_id: (tconst, Guess)}`` for the parked files this can settle.

    ``files`` is ``{file_id: row}`` and ``guesses`` is `stage_match`'s
    readings.  Reads only; the caller places what comes back.

    Folders first: an episode of a series must not be offered to the films.
    """
    answers: dict = {}
    folders = collections.defaultdict(list)
    for file_id in parked:
        row = files.get(file_id)
        readings = guesses.get(file_id)
        if row is None or not readings or readings[0].role in ("extra", "sample"):
            continue
        path = str(row["rel_path"]).replace("\\", "/")
        folder = path.rsplit("/", 1)[0] if "/" in path else ""
        folders[(row["root_id"], folder)].append((file_id, path, readings))

    for (_root, folder), members in folders.items():
        check()                             # cancelled?
        numbered = {}
        for file_id, _path, readings in members:
            season, number = _episode_of(readings)
            if number is not None:
                numbered[file_id] = (season, number)
        # A folder of episodes is all episodes, each with its own number.  A
        # folder of films with order numbers in front passes this too, and is
        # then refused by name: no series is called that.
        pairs = set(numbered.values())
        if (folder and len(numbered) >= MIN_EPISODES
                and len(numbered) == len(members)
                and len(pairs) == len(members)):
            parts = folder.split("/")
            marker = _SEASON_FOLDER_RE.search(parts[-1])
            bare = (marker and len(parts) > 1
                    and not parts[-1][:marker.start()].strip(" ._-"))
            name = " ".join(parts[-2:]) if bare else parts[-1]
            found = series(name, max(n for _s, n in pairs),
                           lookup.titles_named, lookup.seasons)
            if found:
                tconst, season = found
                held = lookup.seasons(tconst)
                top = max(n for _s, n in pairs)
                for file_id, _path, readings in members:
                    stated, number = numbered[file_id]
                    use = stated if stated in held else season
                    guess = dataclasses.replace(
                        readings[0], kind="tv", role="episode", season=use,
                        episode=number, absolute_episode=None)
                    if use is None:
                        # Nobody named a season.  One that holds the whole
                        # run is the season; otherwise the run counts through
                        # several, and `worker.absolute_episodes_placed` is
                        # the rule that knows where each one ends.
                        if len(held) == 1:
                            guess.season = next(iter(held))
                        elif not any(int(c or 0) >= top
                                     for c, _f, _l in held.values()):
                            guess.episode, guess.absolute_episode = None, number
                    answers[file_id] = (tconst, guess)
                continue

        for file_id, path, readings in members:
            check()
            stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            # `S01E02` is never a film.  `1x02` is not trusted to say so:
            # "AAC 2.0x2" is an audio tag.
            if (_EPISODE_PATTERNS[0].search(stem)
                    or _EPISODE_PATTERNS[2].search(stem)):
                continue
            tconst = film(stem, files[file_id]["duration_s"],
                          lookup.titles_named)
            if tconst:
                answers[file_id] = (tconst, dataclasses.replace(
                    readings[0], kind=None, role="main", season=None,
                    episode=None, absolute_episode=None))
    return answers
