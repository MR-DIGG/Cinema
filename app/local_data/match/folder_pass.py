"""Reading a folder as a whole, which nothing else in Match does.  §11.4.13.

`parse.py` is a pure function of ONE path and `resolve.py` scores ONE file
against the catalogue.  Neither can see the file sitting next to it, and two
questions in this library cannot be answered any other way:

**"What episode is this?"** when the number is positional rather than tagged.
`Dragon.Ball.Z.001.480p.DBox.DVD.REGRADE.Dual-Audio.FLAC2.0.x264-SoM.mkv` has
no `S01E01`, no `1x01`, and no dash for the absolute form to anchor on -- just
a bare `001` in the middle.  A rule that reads "the number after the title" as
an episode renames *Apollo 13*, *Furious 7* and *Blade Runner 2049* into
episodes; the thing that separates them is that DBZ has 290 siblings whose
names differ only in that number and whose numbers run 001 to 291 without a
gap.  *Apollo 13* has no sibling called *Apollo 12*.

**"Which season is this folder?"** when the household's split and IMDb's
disagree.  *Alicization* is Sword Art Online season 3, *To The Top* is
Haikyuu!! season 4, and both sit in folders whose files say `S01E01`.  IMDb
carries an air year on every episode, which turns the question into a lookup:
only one Haikyuu!! season aired in 2020.

**The two halves run at opposite ends of the stage, and that is not tidiness.**
Numbering needs only filenames, so it runs before scoring and can improve the
title it hands over.  Season placement needs the tconst, so it can only run
after scoring has produced one.

**Nothing here may park a file.**  Both halves only ever add information to a
guess or correct a season on a file that is already placed.  A folder the rules
cannot read is left exactly as the rest of Match left it.

**And the run says two more things than a number.**  Its *size* vouches for
the title read from its shared prefix -- 26 siblings numbered 01-26 make
*Outlaw Star* a series name in a way that one folder called *Extras* is not --
and its *extent* bounds the series from below: a folder numbered to 291 belongs
to a series of at least 291.  Both are stamped on the readings appended here
(`Guess.run_size`, `Guess.run_extent`) and read by `resolve.py`; neither is
ever written to reading 1.
"""

from __future__ import annotations

import collections
import os
import re

from .parse import _candidate_from_stem, Guess, normalise

#: Below this a "run of numbered files" is not evidence of anything.  Four is
#: the smallest set where a gapless run is unlikely to be a coincidence, and it
#: still catches `JoJo's Bizarre Adventure/OVA`, whose files are named `1`,
#: `2`, `3`, `4`.
MIN_RUN = 4

#: How much of a folder must carry the number before the folder counts as
#: numbered.  Below 1.0 on purpose: a season folder almost always holds an
#: opening or an ending clip beside its episodes, and one `OP & END.mkv` must
#: not disqualify the forty files around it.
RUN_SHARE = 0.6

#: How loose the run may be, as a multiple of how many files carry a number.
#: 1.3 tolerates the handful of missing episodes in a real collection while
#: still refusing a folder whose numbers are years or resolutions.
RUN_SPREAD = 1.3

#: The number may follow a separator the shared prefix stopped short of:
#: ``[drgn] Sailor Moon R - 05`` beside ``[drgn] Sailor Moon R Movie`` shares
#: the prefix up to the ``R``, and what is left is ``- 05``.  Without the
#: leading class that folder read as unnumbered and 154 Sailor Moon episodes
#: carried a season and no number.
_LEADING_NUMBER_RE = re.compile(r"^[\s._-]*(\d{1,4})(?!\d)")

#: Trailing words that introduce the number rather than belonging to the title:
#: `Yakitate!! Japan.E`, `Cowboy Bebop - Ep. `, `Show - Episode `.
#: The leading ``(?:^|[\s._-])`` is not decoration.  Without it the ``e``
#: alternative matches the last letter of *One Piece*, and the prefix
#: ``[Anime Time] One Piece - `` becomes the title *One Piec*.
_NUMBER_WORD_RE = re.compile(
    r"(?:^|[\s._-])(?:e|ep|eps|episode|episodes|#)[\s._-]*$", re.I)


def _longest_common_prefix(names: list) -> str:
    """The longest string every name starts with.

    Computed from the alphabetical extremes rather than by scanning all of
    them: if the smallest and the largest agree on a prefix, everything sorted
    between them does too.
    """
    if not names:
        return ""
    low, high = min(names), max(names)
    i = 0
    while i < len(low) and i < len(high) and low[i] == high[i]:
        i += 1
    return low[:i]


def _title_from_prefix(prefix: str) -> str:
    """The series title hiding in front of the number.

    Trailing digits go first (a common prefix stops mid-number when every file
    is `- 0191`, `- 0192`), then the word that introduced the number, then the
    ordinary title cut -- which is what strips `[Anime Time]`, `480p`, `DBox`
    and the release group.
    """
    text = prefix.rstrip("0123456789")
    text = _NUMBER_WORD_RE.sub("", text)
    title, _year = _candidate_from_stem(text)
    return title


#: How many leading characters decide which files belong to the same naming
#: scheme when a folder holds more than one.
_BUCKET = 4


def _prefix_candidates(stems: list):
    """The prefixes worth testing this folder against, best first.

    **A common prefix over ALL the names is fragile in exactly the case that
    matters.**  A season folder holds forty episodes and an `OP & END.mkv`, and
    that one file drags the shared prefix to the empty string, which then
    matches nothing and the folder reads as unnumbered.  So the majority's own
    prefix is tried too: the names are bucketed by their first few characters
    and the biggest bucket, if it is most of the folder, gets a second attempt.

    Files outside the winning prefix are simply not numbered.  They are the
    openings and the endings, and they were never episodes.
    """
    yield _longest_common_prefix(stems)
    buckets = collections.Counter(s[:_BUCKET] for s in stems)
    head, count = buckets.most_common(1)[0]
    if len(stems) > count >= max(MIN_RUN, RUN_SHARE * len(stems)):
        yield _longest_common_prefix([s for s in stems if s.startswith(head)])


def numbered_folder(file_names: list) -> dict:
    """``{file_name: number}`` when this folder is a numbered run, else ``{}``.

    The test is deliberately about the SET.  One name proves nothing; a
    template shared by most of the folder, with a distinct dense run of numbers
    in the same position, is the evidence.
    """
    # Case-folded: `[drgn] Sailor Moon Supers - 01` and `[drgn] Sailor Moon
    # SuperS Special` share their prefix only when the case is ignored, and
    # a shared prefix that stops one letter short of the number makes the
    # whole folder read as unnumbered (41 SuperS episodes, before this).
    stems = [os.path.splitext(n)[0].lower() for n in file_names]
    if len(stems) < MIN_RUN:
        return {}
    for prefix in _prefix_candidates(stems):
        found = {}
        for name, stem in zip(file_names, stems):
            if not stem.startswith(prefix):
                continue
            m = _LEADING_NUMBER_RE.match(stem[len(prefix):])
            if m:
                found[name] = int(m.group(1))
        if len(found) < max(MIN_RUN, RUN_SHARE * len(stems)):
            continue
        values = sorted(found.values())
        if len(set(values)) != len(values):
            continue
        if (values[-1] - values[0]) > len(values) * RUN_SPREAD:
            continue
        return found
    return {}


def number_episodes(files, readings_by_id, report=None) -> int:
    """Add a numbering reading to every file in a folder that is a numbered run.

    ``files`` is an iterable of ``(file_id, root_id, rel_path)``.  Returns how
    many files gained a reading.

    **A new reading, never an edit to reading 1.**  `readings()` documents its
    first entry as `parse_path` unchanged, and half of `worker.decide_readings`
    rests on that: the primary is tried first and wins whenever it succeeds, so
    no file the current parser places can move.  A folder-derived number is
    exactly the kind of thing that belongs further down that list.

    **Never at a root's top level.**  `E:\\Film Archive` is 4,278 films in one
    flat folder; a rule hunting numeric runs there could do real damage, and
    the guard is cheaper than the argument about whether it would.
    """
    groups = collections.defaultdict(list)
    for file_id, root_id, rel_path in files:
        path = str(rel_path).replace("\\", "/")
        if "/" not in path:
            continue                        # a root's top level -- never
        folder, name = path.rsplit("/", 1)
        groups[(root_id, folder)].append((file_id, name))

    added = 0
    for (_root_id, folder), members in groups.items():
        numbers = numbered_folder([name for _fid, name in members])
        if not numbers:
            continue
        # The title keeps its case: the prefix is cut from the original
        # stems of the files the run numbered, not from the folded copies.
        stems = [os.path.splitext(n)[0] for _f, n in members if n in numbers]
        prefix_title = _title_from_prefix(_longest_common_prefix(stems))
        top_folder = folder.split("/")[0]
        folder_title, folder_year = _candidate_from_stem(top_folder)
        starts_at_one = min(numbers.values()) <= 1
        # The two things the RUN says about every file in it, over and above
        # the number it gives each one.  Its size vouches for the prefix
        # title (reading 5 only -- the top-level folder's name is not what
        # the siblings agree on); its extent bounds the series from below,
        # for both readings, because a folder numbered to 291 cannot be a
        # series of 277 whichever name it goes by.
        run_size = len(numbers)
        run_extent = max(numbers.values())

        for file_id, name in members:
            number = numbers.get(name)
            if number is None:
                continue
            existing = readings_by_id.get(file_id)
            if not existing:
                continue
            primary = existing[0]
            if primary.season is not None and primary.episode is not None:
                continue                    # the filename already said so
            # De-duplicated on what the scorer reads INCLUDING the number:
            # `readings()` keys on (title, year, kind) alone, and reading 4
            # -- the top-level folder -- is that same key with no number, so
            # keying the same way silently dropped the run's reading for
            # every file whose name happened to parse as television.  Six
            # One Piece files whose titles begin `10' Survival Rate` parked
            # on exactly that.
            seen = {(g.norm_title, g.year, g.kind, g.episode,
                     g.absolute_episode) for g in existing}
            gained = False
            for title, year, reading_no in ((prefix_title, primary.year, 5),
                                            (folder_title, folder_year, 6)):
                if not title:
                    continue
                guess = Guess(
                    title=title, year=year, kind="tv",
                    role="episode", source="folder", reading_no=reading_no)
                # A run that starts at 1 is episode numbering inside whatever
                # season this folder is; a run that starts at 14 or 89 is the
                # series' absolute numbering, and only `place_seasons` -- which
                # can see the catalogue's season boundaries -- may turn that
                # into a season and an episode.
                if starts_at_one:
                    guess.episode = number
                else:
                    guess.absolute_episode = number
                guess.run_extent = run_extent
                if reading_no == 5:
                    guess.run_size = run_size
                guess.norm_title = normalise(title)
                key = (guess.norm_title, guess.year, guess.kind,
                       guess.episode, guess.absolute_episode)
                if guess.norm_title and key not in seen:
                    seen.add(key)
                    existing.append(guess)
                    gained = True
            if gained:
                added += 1

    if report and added:
        report("folder numbering: %d file(s) gained an episode number" % added)
    return added


# ------------------------------------------------------------ season placement

def seasons_containing_year(seasons: dict, year) -> list:
    """Which seasons were on the air in `year`, from `index.Lookup.seasons()`."""
    if not year:
        return []
    out = []
    for number, (_count, first, last) in seasons.items():
        if first and last and int(first) <= int(year) <= int(last):
            out.append(number)
        elif first and not last and int(first) == int(year):
            out.append(number)
    return sorted(out)


def seasons_big_enough(seasons: dict, file_count: int) -> set:
    """Seasons with room for this many files.

    **One-directional, and that is the rule Ian set.**  A season with fewer
    episodes than the folder has files cannot be it.  A season with MORE is
    perfectly possible -- it means the collection is missing episodes, which is
    a fact about the household and never evidence against the catalogue.
    """
    return {n for n, (count, _f, _l) in seasons.items()
            if not count or int(count) >= file_count}


def place_seasons(placements, folders_by_file, seasons_for, pinned_seasons=None,
                  report=None) -> int:
    """Give each folder of episodes the season the catalogue actually calls it.

    ``placements`` is `worker.stage_match`'s ``{tconst: [placement dict]}``,
    mutated in place.  ``folders_by_file`` is ``{file_id: (root_id, folder,
    year)}``.  ``seasons_for`` is `index.Lookup.seasons`.  ``pinned_seasons``
    is ``{"<root_id>/<folder>": season}`` from `matched_pin.pin_season`.

    **Only two things are ever rewritten**, because a season that is already
    right is the commonest case in the library and touching it could only make
    it wrong:

    *A folder whose season a person pinned.*  The pin is the answer; it
    replaces the season and leaves the episode number alone.

    *A folder in a season collision.*  Two folders of one series both claiming
    season 1 cannot both be season 1 -- that is the shape every sub-series
    makes, because its files say `S01E01` and so do the real season 1's.  Only
    then does the ladder run, and only for the folders in the collision.

    The ladder, strongest first: the air year, then the air year narrowed by
    which seasons are big enough, then elimination against the seasons this
    series' other folders have already taken.  A folder none of that settles is
    left alone and stays visibly wrong, which is the honest outcome.
    """
    pinned_seasons = pinned_seasons or {}
    changed = 0

    for tconst, rows in placements.items():
        seasons = seasons_for(tconst) or {}
        groups = collections.defaultdict(list)
        for row in rows:
            where = folders_by_file.get(row.get("file_id"))
            if where is None:
                continue
            groups[(where[0], where[1])].append((row, where[2]))

        claimed = collections.Counter()
        for key, members in groups.items():
            for row, _year in members:
                if row.get("season_number") is not None:
                    claimed[(key, row["season_number"])] += 1
        # Which season each folder claims, when it claims exactly one.
        folder_claim = {}
        for (key, season), _n in claimed.items():
            folder_claim.setdefault(key, set()).add(season)
        single = {k: next(iter(v)) for k, v in folder_claim.items()
                  if len(v) == 1}
        collided = {s for s, n in collections.Counter(single.values()).items()
                    if n > 1}

        settled = {s for k, s in single.items() if s not in collided}

        for key, members in groups.items():
            folder_key = "%s/%s" % key
            pinned = pinned_seasons.get(folder_key)
            claim = single.get(key)
            # A folder that claims NO season is derived; a folder that claims
            # SEVERAL is left alone.  `Lucifer/Featurettes/` holds `Season 1 -
            # Gag Reel` beside `Season 5 - Deleted Scenes`, and the only
            # season big enough for twenty files was 3 -- so every featurette
            # became season 3.  Several stated seasons are several answers,
            # not a missing one.
            claims_any = bool(folder_claim.get(key))
            needs = (pinned is not None
                     or (claim is not None and claim in collided)
                     or not claims_any)
            if not needs:
                continue

            if pinned is not None:
                season = int(pinned)
            else:
                season = _derive_season(
                    seasons, members, settled,
                    absolute_only=all(r.get("season_number") is None
                                      for r, _y in members))
            if season is None:
                continue

            for row, _year in members:
                if row.get("season_number") != season:
                    row["season_number"] = season
                    changed += 1
            settled.add(season)

    if report and changed:
        report("season placement: %d file(s) re-seasoned" % changed)
    return changed


def _derive_season(seasons: dict, members: list, taken: set,
                   absolute_only: bool = False):
    """One folder's season, or ``None`` when nothing settles it."""
    if not seasons:
        return None
    years = {y for _row, y in members if y}
    file_count = len(members)

    candidates = set(seasons)
    big_enough = seasons_big_enough(seasons, file_count)
    if big_enough:
        candidates &= big_enough

    # A folder's year is evidence only when it is not the series' own first
    # year.  `Haikyuu!! To The Top · 2020` says 2020 against a series stamped
    # 2014, and 2020 names season 4; `Smallville · 2001 - Season 08` says 2001
    # against a series stamped 2001, and 2001 names season 1 -- which is what
    # every folder under a house-format series folder says, because the year
    # in the name is the series' and not the folder's.  Smallville's seasons
    # 3-10 all became season 1 before this line existed: `Featurettes/Season
    # 8/` claimed 8 beside the real `Season 8/`, the collision sent both
    # through the ladder, and the ladder took 2001 at its word.
    first_year = min((int(f) for _c, f, _l in seasons.values() if f),
                     default=None)
    by_year = set()
    for year in years:
        if first_year is not None and int(year) == first_year:
            continue
        by_year |= set(seasons_containing_year(seasons, year))
    if by_year and (candidates & by_year):
        candidates &= by_year

    if len(candidates) == 1:
        return next(iter(candidates))

    free = candidates - taken
    if len(free) == 1:
        return next(iter(free))
    return None
