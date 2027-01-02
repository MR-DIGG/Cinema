"""Headless checks for the pipeline.  ``python -m app.local_data.selftest``

Runs against a throwaway data folder and a synthetic catalogue, so it never
touches ``%LOCALAPPDATA%\\Cinéma`` and never needs the real eight-gigabyte
``online_data.db``.

Two halves:

* **Pure checks** -- parsing, normalisation, scoring, the config rules.  No
  disk, no ffprobe, instant.
* **Pipeline checks** -- a real Scan, Probe and Match over real video files
  generated with ffmpeg, including the three behaviours that are easy to get
  wrong and expensive to get wrong: a moved file keeping its probe row, a
  deleted file being marked rather than dropped, and an unreachable root
  leaving its files alone.

The pipeline half skips itself with a clear message when ffmpeg or ffprobe is
absent, so the pure checks still run on a machine without them.

This should fold into ``smoke_test.py`` once the UI half of the feature lands;
it lives here for now so the pipeline can be verified before any window exists.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from . import config as config_mod
from . import paths, probe, schema, store, worker
from .match import folder_pass as match_folder_pass
from .match import index as match_index
from .match import parse as match_parse
from .match import filename as match_filename
from .match import resolve as match_resolve
from .match import suggest as match_suggest
from .match import write as match_write

_FAILURES: list[str] = []
_CHECKS = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global _CHECKS
    _CHECKS += 1
    if condition:
        print(f"  ok    {label}")
    else:
        print(f"  FAIL  {label}" + (f" — {detail}" if detail else ""))
        _FAILURES.append(label)


def eq(label: str, got, want) -> None:
    check(label, got == want, f"got {got!r}, want {want!r}")


# ============================================================== pure checks

def check_normalise() -> None:
    print("normalise")
    eq("accents folded", match_parse.normalise("Amélie"), "amelie")
    eq("leading article dropped", match_parse.normalise("The Matrix"), "matrix")
    eq("ampersand spelled out",
       match_parse.normalise("Fire & Ice"), "fire and ice")
    eq("roman numerals to digits", match_parse.normalise("Rocky II"), "rocky 2")
    eq("roman and arabic agree",
       match_parse.normalise("Rocky II"), match_parse.normalise("Rocky 2"))
    eq("punctuation dropped",
       match_parse.normalise("Spider-Man: No Way Home"), "spider man no way home")
    eq("apostrophes closed up",
       match_parse.normalise("Ocean's Eleven"), "oceans eleven")


def check_parse() -> None:
    print("parse_path")

    g = match_parse.parse_path("The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv")
    eq("scene movie title", g.title, "The Matrix")
    eq("scene movie year", g.year, 1999)
    # The parser never produces evidence FOR a movie, so a film-shaped name
    # carries no kind at all; the scorer applies a prior instead.
    eq("scene movie kind is unstated", g.kind, None)

    g = match_parse.parse_path("The Matrix (1999)/The.Matrix.1999.2160p.mkv")
    eq("folder+file agree", g.norm_title, "matrix")
    eq("folder+file year", g.year, 1999)

    g = match_parse.parse_path("Breaking Bad/Season 2/Breaking.Bad.S02E05.1080p.mkv")
    eq("series name from folder", g.title, "Breaking Bad")
    eq("tv kind", g.kind, "tv")
    eq("season", g.season, 2)
    eq("episode", g.episode, 5)
    eq("episode role", g.role, "episode")

    g = match_parse.parse_path("Some Show/Season 1/Some.Show.1x03.mkv")
    eq("1x03 season", g.season, 1)
    eq("1x03 episode", g.episode, 3)

    g = match_parse.parse_path("Blade Runner 2049 (2017)/Blade.Runner.2049.2017.mkv")
    eq("numeric title kept", g.title, "Blade Runner 2049")
    eq("numeric title year", g.year, 2017)

    g = match_parse.parse_path("1917 (2019)/1917.2019.1080p.WEB-DL.mkv")
    eq("year-like title survives", g.norm_title, "1917")
    eq("year-like title year", g.year, 2019)

    g = match_parse.parse_path("Movies/Arrival.2016.1080p/Sample/sample.mkv")
    eq("sample detected", g.role, "sample")

    g = match_parse.parse_path("Alien (1979)/Extras/Deleted Scene 3.mkv")
    eq("extra detected", g.role, "extra")

    g = match_parse.parse_path("Cowboy Bebop/Cowboy Bebop - 07 [1080p].mkv")
    eq("absolute numbering is tv", g.kind, "tv")
    eq("absolute episode", g.absolute_episode, 7)
    g = match_parse.parse_path(
        "Pokemon/Season 25 - Ultimate Journeys/[Anime Time] Pokemon - 1171 - The Spectral Express.mkv")
    eq("a four-digit bare number is read", g.absolute_episode, 1171)
    g = match_parse.parse_path(
        "Marvel's ANIME - Iron Man (English Dub - 720p)/Iron Man - Episode 01.mp4")
    check("a resolution is not a bare number", g.absolute_episode != 720,
          f"{g.absolute_episode}")

    g = match_parse.parse_path("Kill Bill Vol 1 (2003)/kill.bill.cd1.avi")
    eq("part number", g.part, 1)

    g = match_parse.parse_path("Up (2009)/Up.2009.1080p.BluRay.mkv")
    eq("two-letter title survives", g.norm_title, "up")

    # ---- the terminal "<separator> YEAR" field ---------------------------
    # Read before the junk cut and before the first-year rule, so a year
    # inside the title stays there and soft junk tokens stop cutting.
    g = match_parse.parse_path("Godzilla 2000 · 1999.mkv")
    eq("title year kept, trailing year read", (g.title, g.year),
       ("Godzilla 2000", 1999))

    g = match_parse.parse_path("Wonder Woman 1984 · 2020.mkv")
    eq("1984 stays in the title", (g.title, g.year), ("Wonder Woman 1984", 2020))

    g = match_parse.parse_path("Da 5 Bloods · 2020.mkv")
    eq("soft junk 5 kept in the house convention", g.title, "Da 5 Bloods")

    g = match_parse.parse_path("Happiest Season · 2020.mkv")
    eq("soft junk season kept in the house convention", g.title,
       "Happiest Season")

    g = match_parse.parse_path("Donnie Darko (Extended) · 2001.mkv")
    eq("extended stays hard", (g.title, g.year), ("Donnie Darko", 2001))

    # The guard: a year mid-string is not a terminal year field.
    g = match_parse.parse_path("Mad Men · 2007 - Earth Day 1970.mkv")
    eq("terminal-year guard holds", g.year, 2007)

    # The gate: outside the house convention the soft tokens stay junk.
    g = match_parse.parse_path("The Boys Season 1 (1080p x265 q22 FS93 Joy).mkv")
    eq("release-style folder still cuts at season", g.title, "The Boys")


def check_readings() -> None:
    print("parse.readings")

    # The primary is byte-for-byte parse_path, and a plain film path yields
    # nothing else -- no fallback may ever run where none is needed.
    rs = match_parse.readings("Movies/The Matrix (1999)/The.Matrix.1999.mkv")
    eq("primary is parse_path",
       (rs[0].title, rs[0].year, rs[0].reading_no),
       (match_parse.parse_path("Movies/The Matrix (1999)/The.Matrix.1999.mkv").title,
        1999, 1))
    eq("plain film path has one reading", len(rs), 1)

    # `The.Adventures.of.Tintin.S01` USED to need reading 2: the season folder
    # went unrecognised, the primary title came out `adventures of tintin s01`
    # and only the fallback could rescue it.  Since the season-folder rule
    # stopped being anchored (2026-08-28) the PRIMARY reads it, which is the
    # improvement -- so what is asserted here is the primary, not the fallback.
    rs = match_parse.readings(
        "The Adventures of Tin Tin/The.Adventures.of.Tintin.S01/"
        "The.Adventures.of.Tintin.S01E01.mkv")
    check("a season folder no longer poisons the title",
          rs[0].title == "The Adventures of Tintin"
          and rs[0].kind == "tv" and rs[0].season == 1,
          str([(g.reading_no, g.title) for g in rs]))

    # Reading 2 still exists for the shape that still needs it: the marker
    # trails the title and there is no folder above holding the series name.
    by_no = {g.reading_no: g for g in
             match_parse.readings("Some Show Series 3.mkv")}
    check("trailing season marker stripped", 2 in by_no
          and by_no[2].title == "Some Show"
          and by_no[2].kind == "tv" and by_no[2].season == 3,
          str(sorted(by_no)))

    # The walk-up past a season folder must not land on a generic parent.
    # `Shows/Fargo Season 2/` used to come out as *Shows*.
    eq("a season folder keeps the title in front of its marker",
       match_parse.parse_path("Shows/Fargo Season 2/ep one.mkv").title,
       "Fargo")

    # Four digits for the episode.  The three-digit cap read `S24E1158` as
    # episode 115 and dropped the 8, on 282 files in the live library.
    eq("a four-digit episode is not truncated",
       match_parse.parse_path(
           "Pokemon/Season 24/Pokémon · 1997 - S24E1158 - x.mkv").episode, 1158)
    eq("and its season is still two digits",
       match_parse.parse_path(
           "Pokemon/Season 24/Pokémon · 1997 - S24E1158 - x.mkv").season, 24)
    # `SPY.x.FAMILY.S01E01-E12` must read as season 1, not eat the episode.
    eq("a season marker does not swallow the episode",
       match_parse.parse_path(
           "SPY x FAMILY/SPY.x.FAMILY.S01E01-E12.BluRay/"
           "Spy x Family · 2022 - S01E03 - x.mkv").episode, 3)
    # A film whose title is two numbers around an x is not an episode.
    eq("10x10 is a film, not season 10 episode 10",
       match_parse.parse_path("10x10 · 2018.mp4").kind, None)

    # **A title may not end in the house separator.**  `The X-Files · 1993 -
    # Extras` walked to `"The X-Files ·"`, and a normalised title carrying a
    # trailing separator misses the index outright -- which is how *Sword Art
    # Online: Alicization*, a name IMDb holds verbatim as an aka, came back
    # `no_candidate` at score 0.0 on 30 files.
    eq("a dangling separator is stripped off the title",
       match_parse.parse_path(
           "The X-Files · 1993/The X-Files · 1993 - Extras/clip.mkv").title,
       "The X-Files")
    eq("and the year in front of it still reads",
       match_parse.parse_path(
           "The X-Files · 1993/The X-Files · 1993 - Extras/clip.mkv").year,
       1993)

    # A DECORATED extras folder is an extras folder, and this feeds `role`.
    # Exact-equality matching recognised 112 of 482 such files; the other 370
    # counted as episodes, which is where two bogus titles in the live library
    # came from (a 2010 film called *Grimm* holding 14 behind-the-scenes clips).
    eq("a decorated extras folder marks its files",
       match_parse.parse_path(
           "Mad Men · 2007/Mad Men · 2007 - Extras/thing.mkv").role, "extra")
    eq("a creditless-openings folder counts too",
       match_parse.parse_path(
           "Naruto Shippuden/NC/NCED/op.mkv").role, "extra")
    eq("an ordinary episode is still not an extra",
       match_parse.parse_path(
           "Mad Men · 2007/Mad Men · 2007 - Season 01/"
           "Mad Men · 2007 - S01E02 - x.mkv").role, "episode")

    # Reading 3: the filename cut at its episode marker, for when the folder
    # is worse than the file.
    rs = match_parse.readings(
        "Cowboy Bebop Remake/Cowboy Bebop · 1998 - S01E01 - Asteroid Blues.mkv")
    by_no = {g.reading_no: g for g in rs}
    # norm_title is asserted rather than title: the raw prefix keeps a stray
    # "·" ("Cowboy Bebop ·"), which normalise() eats -- invisible to lookup.
    check("filename reading beats a bad folder", 3 in by_no
          and by_no[3].norm_title == "cowboy bebop" and by_no[3].year == 1998
          and by_no[3].season == 1 and by_no[3].episode == 1,
          str([(g.reading_no, g.norm_title, g.year) for g in rs]))

    # De-dup is on (norm_title, year, kind), NOT the title alone: a fallback
    # whose only correction is the year must survive -- it is precisely the
    # case reading 3 exists for.
    rs = match_parse.readings(
        "Hazbin Hotel · 2024/Hazbin Hotel · 2024 - Season 01/"
        "Hazbin Hotel · 2019 - S01E01 - Overture.mkv")
    years = {g.reading_no: g.year for g in rs}
    check("year-only correction survives de-dup",
          years.get(1) == 2024 and years.get(3) == 2019, str(years))

    # Reading 4 fires only where the folder shape already says television...
    rs = match_parse.readings(
        "Mad Men · 2007/Mad Men · 2007 - Extras/Some Making Of.mkv")
    by_no = {g.reading_no: g for g in rs}
    check("decorated extras folder opens the gate", 4 in by_no
          and by_no[4].title == "Mad Men" and by_no[4].kind == "tv",
          str([(g.reading_no, g.title) for g in rs]))

    # ...and never for a film filed under a category folder: ungated, this
    # reading is folder voting, and Horror/ would match the film "Horror".
    rs = match_parse.readings("Horror/Some Film · 1999/Some Film · 1999.mkv")
    check("category folder does not open the gate",
          all(g.reading_no != 4 for g in rs),
          str([(g.reading_no, g.title) for g in rs]))


def check_resolution() -> None:
    print("resolution_class")
    eq("uhd", schema.resolution_class(3840), "4k")
    eq("scope uhd counts as 4k", schema.resolution_class(3840), "4k")
    eq("cinemascope 4k by width", schema.resolution_class(3412), "4k")
    eq("1080p", schema.resolution_class(1920), "1080p")
    eq("720p", schema.resolution_class(1280), "720p")
    eq("sd", schema.resolution_class(720), "sd")
    eq("unknown", schema.resolution_class(None), None)
    # Both axes are asked and the higher reading wins (2026-09-02).  Width
    # alone called every 4:3 1080-row remaster 720p -- Cowboy Bebop's 1998 run
    # at 1448x1080 read as the lesser copy beside its 2021 remake.
    eq("4:3 at 1080 rows is 1080p", schema.resolution_class(1448, 1080), "1080p")
    eq("4:3 at 1080 rows, pillarboxed narrower", schema.resolution_class(1440, 1080), "1080p")
    eq("4:3 at 720 rows is 720p, not sd", schema.resolution_class(960, 720), "720p")
    eq("scope 1080 stays 1080p by width", schema.resolution_class(1920, 800), "1080p")
    eq("scope uhd stays 4k by width", schema.resolution_class(3840, 1600), "4k")
    eq("1040 rows still counts as 1080p", schema.resolution_class(1916, 1040), "1080p")
    eq("neither axis can LOWER the answer", schema.resolution_class(1920, 480), "1080p")
    eq("height alone is enough", schema.resolution_class(None, 1080), "1080p")
    eq("sd on both axes", schema.resolution_class(720, 576), "sd")
    # And the UPDATE the rule change promises: stored rows are re-derived
    # from their raw axes on the next Probe, whatever it finds to probe.
    con = sqlite3.connect(":memory:")
    con.executescript(schema.LOCAL_SQL)
    con.executemany(
        "INSERT INTO local_file (file_id, root_id, rel_path, probe_status,"
        " width, height, resolution_class) VALUES (?,?,?,?,?,?,?)",
        [(1, "r1", "a.mkv", "ok", 1448, 1080, "720p"),     # the bug
         (2, "r1", "b.mkv", "ok", 1920, 1080, "1080p"),    # already right
         (3, "r1", "c.mkv", "failed", 1448, 1080, "720p"),  # not probed: left
         (4, "r1", "d.mkv", "ok", 960, 720, "sd")])        # the other rung
    eq("reclassify touches exactly the rows the rule moved",
       probe.reclassify(con), 2)
    eq("and writes the new class",
       [r[0] for r in con.execute(
           "SELECT resolution_class FROM local_file ORDER BY file_id")],
       ["1080p", "1080p", "720p", "720p"])
    eq("a second pass finds nothing to do", probe.reclassify(con), 0)
    con.close()


class _Row(dict):
    """Stand-in for sqlite3.Row in the scoring checks."""
    def __getitem__(self, key):
        return self.get(key)


def check_scoring() -> None:
    print("resolve.decide")
    guess = match_parse.Guess(title="The Matrix", norm_title="matrix",
                              year=1999, kind=None)

    # ``kind`` here is a CATALOGUE value and correctly stays a string --
    # guesses say "tv" or None, candidates say "movie" or "tv".
    def cand(tconst, year, runtime=136, votes=100000, weight=1.0, kind="movie"):
        return _Row(tconst=tconst, media_kind=kind, year=year,
                    runtime_min=runtime, imdb_votes=votes, match_weight=weight)

    d = match_resolve.decide(guess, [cand("tt0133093", 1999)], 136 * 60, 0.72, 0.10)
    check("clear winner accepted", d.accepted and d.tconst == "tt0133093",
          f"{d.reason} score={d.score}")

    twins = [cand("tt1", 1999, runtime=136), cand("tt2", 1999, runtime=136)]
    d = match_resolve.decide(guess, twins, 136 * 60, 0.72, 0.10)
    check("identical twins refused on margin",
          not d.accepted and d.reason == "below_margin", d.reason)

    d = match_resolve.decide(guess, [cand("tt9", 1962, runtime=20, votes=3)],
                             136 * 60, 0.72, 0.10)
    check("wrong year and runtime refused",
          not d.accepted and d.reason == "below_score", f"{d.reason} {d.score}")

    d = match_resolve.decide(guess, [], None, 0.72, 0.10)
    eq("no candidates", d.reason, "no_candidate")

    d = match_resolve.decide(match_parse.Guess(), [cand("tt1", 1999)], None,
                             0.72, 0.10)
    eq("unparsed guess", d.reason, "unparsed")

    # Duration is the disambiguator Probe exists to provide: same title, same
    # year, different runtime.
    remakes = [cand("ttA", 1999, runtime=136), cand("ttB", 1999, runtime=52)]
    d = match_resolve.decide(guess, remakes, 136 * 60, 0.72, 0.10)
    check("runtime separates same-year candidates",
          d.accepted and d.tconst == "ttA", f"{d.reason} score={d.score}")

    d = match_resolve.decide(guess, [cand("tt1", 1999)], None, 0.72, 0.10)
    check("single candidate still accepted without duration", d.accepted, d.reason)

    # The margin must be kept even when the top score is very high.
    strong = [cand("tt1", 1999, runtime=136), cand("tt2", 1999, runtime=137)]
    d = match_resolve.decide(guess, strong, 136 * 60, 0.72, 0.10)
    check("high score does not bypass the margin",
          not d.accepted and d.reason == "below_margin",
          f"{d.reason} score={d.score}")

    # ---- the four kind arms ----------------------------------------------
    # An unstated kind against a TV row is a prior, sized to rank and never
    # to veto: a TV-catalogued one-off with exact title, year and runtime
    # must clear the bar despite it.
    tv_guess = match_parse.Guess(title="Tin Man", norm_title="tin man",
                                 year=2007, kind=None)
    d = match_resolve.decide(tv_guess, [cand("tt1", 2007, runtime=90,
                                             kind="tv")], 90 * 60, 0.72, 0.10)
    check("kind prior cannot veto strong evidence",
          d.accepted and d.tconst == "tt1", f"{d.reason} score={d.score}")

    # Stated evidence still can: a file that parses as an episode is refused
    # against a film even when everything else agrees.
    ep_guess = match_parse.Guess(title="Tin Man", norm_title="tin man",
                                 year=2007, kind="tv", season=1, episode=1)
    d = match_resolve.decide(ep_guess, [cand("tt1", 2007, runtime=90,
                                             kind="movie")], 90 * 60, 0.72, 0.10)
    check("kind evidence still vetoes",
          not d.accepted and d.reason == "below_score",
          f"{d.reason} score={d.score}")

    # ---- episode runtime is not a series runtime -------------------------
    # An 11-minute cartoon episode against the series' 23-minute figure must
    # clear the bar; a film with the same mismatch must not.
    show = match_parse.Guess(title="Some Show", norm_title="some show",
                             year=2010, kind="tv", season=1, episode=1)
    d = match_resolve.decide(show, [cand("tt1", 2010, runtime=23, kind="tv")],
                             11 * 60, 0.72, 0.10)
    check("episode runtime mismatch does not veto",
          d.accepted and d.tconst == "tt1", f"{d.reason} score={d.score}")

    film = match_parse.Guess(title="Some Film", norm_title="some film",
                             year=2010, kind=None)
    d = match_resolve.decide(film, [cand("tt1", 2010, runtime=23)],
                             11 * 60, 0.72, 0.10)
    check("film runtime mismatch still vetoes",
          not d.accepted and d.reason == "below_score",
          f"{d.reason} score={d.score}")

    # The bonus stays for episodes: within tolerance of the series figure it
    # is what separates two same-named series in a margin fight.
    rivals = [cand("ttA", 2010, runtime=23, kind="tv"),
              cand("ttB", 2010, runtime=45, kind="tv")]
    d = match_resolve.decide(show, rivals, 23 * 60, 0.72, 0.10)
    check("episode runtime bonus breaks the series tie",
          d.accepted and d.tconst == "ttA", f"{d.reason} score={d.score}")

    # ---- the folder vouches for a title -----------------------------------
    # A yearless title against a row with no runtime sits at 0.64 whether it
    # is *Outlaw Star* or *Extras*.  The run is what separates them, and only
    # a reading the folder pass stamped with a run gets the credit.
    lone = match_parse.Guess(title="Outlaw Star", norm_title="outlaw star",
                             kind="tv", episode=7, reading_no=1)
    row = [cand("tt0266171", 1998, runtime=None, votes=4435, kind="tv")]
    d = match_resolve.decide(lone, row, 24 * 60, 0.72, 0.10)
    check("a yearless title with no runtime parks on its own",
          not d.accepted and d.reason == "below_score", f"{d.reason} {d.score}")
    vouched = match_parse.Guess(title="Outlaw Star", norm_title="outlaw star",
                                kind="tv", episode=7, reading_no=5,
                                run_size=26, run_extent=26)
    d = match_resolve.decide(vouched, row, 24 * 60, 0.72, 0.10)
    check("the same title read from a numbered run clears the bar",
          d.accepted and d.tconst == "tt0266171", f"{d.reason} {d.score}")
    check("and the record says why", "run" in d.candidates[0].reasons)

    # ---- the headroom invariant, as arithmetic ---------------------------
    # No penalty reachable from a defaulted field may exceed the headroom
    # above the accept bar; this fails the build rather than a review.
    ceiling = (match_resolve.W_TITLE_PRIMARY + match_resolve.W_YEAR_EXACT
               + match_resolve.W_RUNTIME_OK + match_resolve.W_KIND_AGREES
               + match_resolve.W_POPULARITY)
    headroom = round(ceiling - config_mod.Config().accept_score, 4)
    prior_swing = round(match_resolve.W_KIND_FILM_PRIOR
                        + abs(match_resolve.P_KIND_UNLIKELY), 4)
    check("kind prior swing inside the headroom", prior_swing < headroom,
          f"swing {prior_swing} vs headroom {headroom}")
    episode_swing = round(match_resolve.W_RUNTIME_OK
                          + abs(match_resolve.P_RUNTIME_WRONG_EPISODE), 4)
    check("episode runtime swing inside the headroom",
          episode_swing < headroom,
          f"swing {episode_swing} vs headroom {headroom}")
    # The run term is a bonus with no penalty arm, so its swing is its size;
    # it may lift a file over the bar and can never refuse one.
    check("run term swing inside the headroom",
          match_resolve.W_TITLE_RUN < headroom and match_resolve.W_TITLE_RUN > 0)


def check_reading_chain() -> None:
    print("worker.decide_readings")

    def cand(tconst, year, runtime=45, votes=100000, kind="tv"):
        return _Row(tconst=tconst, media_kind=kind, year=year,
                    runtime_min=runtime, imdb_votes=votes, match_weight=1.0)

    def g(norm, year=2010, kind="tv", reading_no=1):
        return match_parse.Guess(title=norm, norm_title=norm, year=year,
                                 kind=kind, reading_no=reading_no)

    # A no_candidate primary falls through to a fallback that matches.
    table = {"unknown thing": [], "known show": [cand("tt1", 2010)]}
    d, won = worker.decide_readings(
        [g("unknown thing"), g("known show", reading_no=3)],
        lambda n: table.get(n, []), 45 * 60, 0.72, 0.10)
    check("retry after no_candidate", d.accepted and d.tconst == "tt1"
          and won.reading_no == 3, f"{d.reason} {d.tconst}")

    # A below_margin on ANY reading halts the chain -- a vaguer reading must
    # not launder a known ambiguity into an unexamined confidence.
    twins = [cand("ttA", 2010), cand("ttB", 2010)]
    table = {"ambiguous show": twins, "known show": [cand("tt1", 2010)]}
    d, won = worker.decide_readings(
        [g("ambiguous show"), g("known show", reading_no=3)],
        lambda n: table.get(n, []), 45 * 60, 0.72, 0.10)
    check("below_margin halts the chain",
          not d.accepted and d.reason == "below_margin", f"{d.reason}")

    # ...but a reading that ADDS evidence to the SAME title is not vaguer, and
    # runs.  One Piece with no year ties two rows; the filename's 1999 is the
    # reading that decides it, and the old halt never reached it.
    op_rows = [cand("tt_old", 1999, runtime=24),
               cand("tt_new", 2027, runtime=24, votes=0)]
    table = {"one piece": op_rows}
    yearless = worker.decide_readings(
        [g("one piece", year=None)], lambda n: table.get(n, []),
        24 * 60, 0.72, 0.10)[0]
    # Pinned so the check below is about the halt and not about the bar: a
    # fixture whose primary merely scored low would let the fallback run
    # under the OLD rule too, and the check would pass against it.
    eq("the yearless reading is a margin tie", yearless.reason, "below_margin")
    d, won = worker.decide_readings(
        [g("one piece", year=None), g("one piece", year=1999, reading_no=3)],
        lambda n: table.get(n, []), 24 * 60, 0.72, 0.10)
    check("a reading that adds a year runs past the halt",
          d.accepted and d.tconst == "tt_old" and won.reading_no == 3,
          f"{d.reason} {d.tconst}")
    # A kind is evidence too: the extras folder says nothing, the series
    # folder says tv, and the series wins outright over two same-year films.
    grimm = [cand("tt_film_a", 2011, kind="movie"),
             cand("tt_film_b", 2011, kind="movie", runtime=44),
             cand("tt_series", 2011, kind="tv")]
    table = {"grimm": grimm}
    d, won = worker.decide_readings(
        [g("grimm", year=2011, kind=None),
         g("grimm", year=2011, kind="tv", reading_no=4)],
        lambda n: table.get(n, []), 45 * 60, 0.72, 0.10)
    check("a reading that adds a kind runs past the halt",
          d.accepted and d.tconst == "tt_series" and won.reading_no == 4,
          f"{d.reason} {d.tconst}")
    # A different title is a substitution, however much it states.
    table = {"ambiguous show": twins, "known show": [cand("tt1", 2010)]}
    d, won = worker.decide_readings(
        [g("ambiguous show", year=None),
         g("known show", year=2010, reading_no=3)],
        lambda n: table.get(n, []), 45 * 60, 0.72, 0.10)
    check("a different title is still halted",
          not d.accepted and d.reason == "below_margin", f"{d.reason}")
    # A larger episode claim is evidence too: the run's extent is what the
    # count question needs, and it arrives on a reading after the one that
    # tied.
    d, won = worker.decide_readings(
        [g("one piece", year=None),
         match_parse.Guess(title="one piece", norm_title="one piece",
                           kind="tv", episode=160, reading_no=5,
                           run_size=206, run_extent=206)],
        lambda n: {"one piece": op_rows}.get(n, []), 24 * 60, 0.72, 0.10,
        seasons_for={"tt_old": {1: (1175, 1999, 2026)},
                     "tt_new": {1: (8, 2027, 2027)}}.get)
    check("a reading that adds a larger episode claim runs past the halt",
          d.accepted and d.tconst == "tt_old" and won.reading_no == 5,
          f"{d.reason} {d.tconst}")
    # ---- a pinned file is placed by the reading that knows the episode ----
    prim = match_parse.Guess(title="Shokugeki no Souma", norm_title="shokugeki",
                             kind="tv", absolute_episode=1, role="episode")
    run = match_parse.Guess(title="Shokugeki no Souma", norm_title="shokugeki",
                            kind="tv", episode=1, role="episode",
                            reading_no=5, run_size=24, run_extent=24)
    chosen = worker.pinned_reading([prim, run])
    check("a pin takes the reading with an episode",
          chosen.reading_no == 5 and chosen.episode == 1)
    extra = match_parse.Guess(title="NC", norm_title="nc", kind="tv",
                              role="extra")
    nc_run = match_parse.Guess(title="Show", norm_title="show", kind="tv",
                               episode=3, role="episode", reading_no=5)
    chosen = worker.pinned_reading([extra, nc_run])
    check("but an extra stays an extra whichever reading numbers it",
          chosen.episode == 3 and chosen.role == "extra", chosen.role)
    check("and with nothing better the primary stands",
          worker.pinned_reading([extra]) is extra)
    # Season and episode weigh the same and the primary wins a tie: the
    # season must not be thrown away for a reading that only has the number.
    sm1 = match_parse.Guess(title="1-) Original", norm_title="1 original",
                            kind="tv", season=2, absolute_episode=5,
                            role="episode")
    sm5 = match_parse.Guess(title="Sailor Moon", norm_title="sailor moon",
                            kind="tv", episode=5, role="episode", reading_no=5,
                            run_size=43, run_extent=43)
    picked = worker.pinned_reading([sm1, sm5])
    check("a pin keeps the reading with the season",
          picked is sm1, f"reading {picked.reading_no}")
    eq("and the run then supplies the episode",
       worker.numbered_by_run(picked, [sm1, sm5]).episode, 5)

    # ---- a film has no episodes, whatever reading placed it ---------------
    placements = {"tt_film": [{"file_id": 1, "file_role": "episode",
                               "season_number": None, "episode_number": 3,
                               "absolute_episode": None},
                              {"file_id": 2, "file_role": "extra",
                               "season_number": 1, "episode_number": None,
                               "absolute_episode": None}],
                  "tt_show": [{"file_id": 3, "file_role": "episode",
                               "season_number": 1, "episode_number": 3}]}
    titles = {"tt_film": {"media_kind": "movie"}, "tt_show": {"media_kind": "tv"}}
    n = worker.films_have_no_episodes(placements, titles)
    check("a film placement loses its episode and becomes a main copy",
          n == 2 and placements["tt_film"][0]["episode_number"] is None
          and placements["tt_film"][0]["file_role"] == "main"
          and placements["tt_film"][1]["file_role"] == "main"
          and placements["tt_film"][1]["season_number"] is None)
    check("a series placement is untouched",
          placements["tt_show"][0]["episode_number"] == 3)
    # And on a series, a file marked nothing at all is an extra; one that
    # claimed a season or a number keeps its role.
    placements["tt_show"] += [
        {"file_id": 4, "file_role": "main", "season_number": None,
         "episode_number": None, "absolute_episode": None},
        {"file_id": 5, "file_role": "main", "season_number": None,
         "episode_number": None, "absolute_episode": 1005},
        {"file_id": 6, "file_role": "episode", "season_number": 1,
         "episode_number": None, "absolute_episode": None}]
    placements["tt_film"].append({"file_id": 7, "file_role": "main",
                                  "season_number": None, "episode_number": None})
    n = worker.series_leftovers_are_extras(placements, titles)
    eq("the unmarked series files become extras", n, 2)
    check("a season alone is not a mark",
          placements["tt_show"][1]["file_role"] == "extra"
          and placements["tt_show"][3]["file_role"] == "extra")
    check("a bare number is", placements["tt_show"][2]["file_role"] == "main")
    eq("a film's main copy is left alone", placements["tt_film"][2]["file_role"], "main")
    lone = {"tt_special": [{"file_id": 8, "file_role": "main", "season_number": None,
                            "episode_number": None, "absolute_episode": None}]}
    worker.series_leftovers_are_extras(lone, {"tt_special": {"media_kind": "tv"}})
    eq("a one-file TV special is its own main copy",
       lone["tt_special"][0]["file_role"], "main")

    # A bare number placed by the catalogue's own episode list, three ways.
    eps = {"tt_mha": {(1, e) for e in range(1, 14)} | {(2, e) for e in range(1, 26)}
                     | {(3, e) for e in range(1, 26)},
           "tt_op": {(1, e) for e in range(1, 62)} | {(2, e) for e in range(62, 78)}}
    titles = {"tt_mha": {"media_kind": "tv"}, "tt_op": {"media_kind": "tv"},
              "tt_none": {"media_kind": "tv"}}
    placements = {
        "tt_mha": [
            {"file_id": 1, "file_role": "episode", "season_number": 2,
             "episode_number": None, "absolute_episode": 14},     # S2E01 by count
            {"file_id": 2, "file_role": "episode", "season_number": 3,
             "episode_number": None, "absolute_episode": 39},     # S3E01 by count
            {"file_id": 3, "file_role": "episode", "season_number": 1,
             "episode_number": None, "absolute_episode": 5},      # (1, 5) is real
            {"file_id": 4, "file_role": "episode", "season_number": 2,
             "episode_number": None, "absolute_episode": 39},     # lands in 3, folder says 2
            {"file_id": 5, "file_role": "episode", "season_number": None,
             "episode_number": None, "absolute_episode": 900},    # past every season
            {"file_id": 6, "file_role": "extra", "season_number": 2,
             "episode_number": None, "absolute_episode": 14}],
        "tt_op": [
            {"file_id": 7, "file_role": "episode", "season_number": 1,
             "episode_number": 63, "absolute_episode": None},     # placed wrong: S1 has no 63
            {"file_id": 8, "file_role": "episode", "season_number": None,
             "episode_number": None, "absolute_episode": 70}],    # straight numbering
        "tt_none": [
            {"file_id": 9, "file_role": "episode", "season_number": 1,
             "episode_number": None, "absolute_episode": 3}]}
    n = worker.absolute_episodes_placed(placements, titles, eps)
    eq("five files gained a season and an episode", n, 5)
    mha = {r["file_id"]: (r["season_number"], r["episode_number"]) for r in placements["tt_mha"]}
    eq("counted through the seasons in order", (mha[1], mha[2]), ((2, 1), (3, 1)))
    eq("the number is the episode inside the folder's season when it exists", mha[3], (1, 5))
    eq("a count that lands in another season than the folder said is left bare", mha[4], (2, None))
    eq("a number past every season is left bare", mha[5], (None, None))
    eq("an extra is not touched", mha[6], (2, None))
    op = {r["file_id"]: (r["season_number"], r["episode_number"]) for r in placements["tt_op"]}
    eq("straight numbering re-seasons a pair the catalogue does not have", op[7], (2, 63))
    eq("and places a bare number by which season holds it", op[8], (2, 70))
    eq("a series the catalogue has no episodes for is left alone",
       (placements["tt_none"][0]["season_number"], placements["tt_none"][0]["episode_number"]),
       (1, None))
    # With folders known, a bare number counts only in a numbered run or a
    # folder a person pinned a season to.
    placements = {"tt_mha": [
        {"file_id": 1, "file_role": "episode", "season_number": None,
         "episode_number": None, "absolute_episode": 2},
        {"file_id": 2, "file_role": "episode", "season_number": 2,
         "episode_number": None, "absolute_episode": 14},
        {"file_id": 3, "file_role": "episode", "season_number": 2,
         "episode_number": None, "absolute_episode": 1}]}
    folders = {1: ("r4", "MHA/Jukebox", None), 2: ("r4", "MHA/Season 02", None),
               3: ("r4", "MHA/Nomad", None)}
    n = worker.absolute_episodes_placed(placements, titles, eps, folders_by_file=folders,
                                        run_folders={("r4", "MHA/Season 02")},
                                        season_pinned={"r4/MHA/Nomad"})
    eq("only the run's and the pinned folder's numbers are placed", n, 2)
    eq("a lone number in a folder of three stays bare",
       placements["tt_mha"][0]["episode_number"], None)
    eq("the pinned folder's number is its season's episode",
       (placements["tt_mha"][2]["season_number"], placements["tt_mha"][2]["episode_number"]), (2, 1))
    # A numbered file in the extras folder is an extra, unless it says S00Enn.
    placements = {"tt_show": [
        {"file_id": 1, "file_role": "episode", "season_number": 5,
         "episode_number": 7, "absolute_episode": None},
        {"file_id": 2, "file_role": "episode", "season_number": 0,
         "episode_number": None, "absolute_episode": 1},
        {"file_id": 3, "file_role": "episode", "season_number": 0,
         "episode_number": 1, "absolute_episode": None},
        {"file_id": 4, "file_role": "episode", "season_number": 5,
         "episode_number": 7, "absolute_episode": None}]}
    folders = {1: ("r2", "X · 1993/X · 1993 - Season 00", None),
               2: ("r2", "X · 1993/X · 1993 - Season 00", None),
               3: ("r2", "X · 1993/X · 1993 - Season 00", None),
               4: ("r2", "X · 1993/X · 1993 - Season 05", None)}
    n = worker.extras_folder_holds_extras(placements, {"tt_show": {"media_kind": "tv"}}, folders)
    eq("two numbered files in Season 00 became extras", n, 2)
    check("the 5x07 featurette lost its code, the S00E01 special kept it, the real 5x07 is untouched",
          placements["tt_show"][0]["file_role"] == "extra"
          and placements["tt_show"][0]["episode_number"] is None
          and placements["tt_show"][2]["file_role"] == "episode"
          and placements["tt_show"][3]["file_role"] == "episode")

    # Straight through, or restarting: read off the season folders' names.
    rows = [{"file_id": 1, "file_role": "episode", "season_number": 1, "episode_number": 62},
            {"file_id": 2, "file_role": "episode", "season_number": 2, "episode_number": 63},
            {"file_id": 3, "file_role": "episode", "season_number": 1, "episode_number": 63}]
    folders = {1: ("r4", "OP/Season 01 - East Blue", None), 2: ("r4", "OP/Season 02 - Grand Line", None),
               3: ("r4", "OP/Episode 001-206 Uncropped (480p)", None)}
    check("a household whose season folders carry on from each other numbers straight",
          worker.household_numbers_straight(rows, folders))
    rows[2] = {"file_id": 3, "file_role": "episode", "season_number": 2, "episode_number": 1}
    folders[3] = ("r4", "Bee/Bee and PuppyCat · 2013 - Season 02", None)
    check("and one whose seasons restart at 1 does not",
          not worker.household_numbers_straight(rows, folders))

    # Two folders, one season, both from 1: the longer-named one continues.
    placements = {"tt_fw": [
        {"file_id": 1, "file_role": "episode", "season_number": 3, "episode_number": 1},
        {"file_id": 2, "file_role": "episode", "season_number": 3, "episode_number": 12},
        {"file_id": 3, "file_role": "episode", "season_number": 3, "episode_number": 1},
        {"file_id": 4, "file_role": "episode", "season_number": 3, "episode_number": 12},
        {"file_id": 5, "file_role": "episode", "season_number": 2, "episode_number": 1}]}
    folders = {1: ("r4", "FW/San no Sara", None), 2: ("r4", "FW/San no Sara", None),
               3: ("r4", "FW/San no Sara - Tootsuki Ressha-hen", None),
               4: ("r4", "FW/San no Sara - Tootsuki Ressha-hen", None),
               5: ("r4", "FW/Ni no Sara", None)}
    n = worker.continuation_folders(placements, folders, lambda t: {3: (24, 2017, 2018), 2: (13, 2016, 2016)})
    eq("the continuation's files are renumbered", n, 2)
    eq("by the first folder's last episode",
       (placements["tt_fw"][2]["episode_number"], placements["tt_fw"][3]["episode_number"]), (13, 24))
    eq("the first folder is not", placements["tt_fw"][1]["episode_number"], 12)
    placements["tt_fw"][2]["episode_number"] = 1
    placements["tt_fw"][3]["episode_number"] = 12
    n = worker.continuation_folders(placements, folders, lambda t: {3: (12, 2017, 2018)})
    eq("and not when the catalogue's season is not big enough for both", n, 0)

    # And the same title with nothing new is halted too.
    table = {"ambiguous show": twins}
    d, won = worker.decide_readings(
        [g("ambiguous show"), g("ambiguous show", reading_no=4)],
        lambda n: table.get(n, []), 45 * 60, 0.72, 0.10)
    check("the same title with nothing added is halted",
          not d.accepted and d.reason == "below_margin", f"{d.reason}")

    # The park record is the PRIMARY reading's, not the last one tried.
    table = {"first title": [], "second title": []}
    d, won = worker.decide_readings(
        [g("first title"), g("second title", reading_no=3)],
        lambda n: table.get(n, []), 45 * 60, 0.72, 0.10)
    check("park record keeps the primary reading",
          not d.accepted and won.norm_title == "first title"
          and won.reading_no == 1, f"{won.norm_title}")


# ============================================ decided by a person, and the ten

# ==================================================== the name a title deserves

def check_filenames() -> None:
    """`filename.py` — the inverse of the parser, and the invariant that says so."""
    print("match.filename")
    T = match_filename.target_filename
    eq("a colon becomes a spaced dash",
       T("Godzilla: King of the Monsters!", 1956, ".mkv"),
       "Godzilla - King of the Monsters! · 1956.mkv")
    eq("a slash becomes a dash", T("50/50", 2011, ".mp4"), "50-50 · 2011.mp4")
    # Measured: every asterisk in the live library is a censor, and one rule
    # cannot serve both of these.
    eq("a star inside a word becomes a dash",
       T("Totally F***ed Up", 1993, ".mkv"), "Totally F---ed Up · 1993.mkv")
    eq("a star at a word's end just goes",
       T("Thunderbolts*", 2025, ".mp4"), "Thunderbolts · 2025.mp4")
    eq("a question mark goes",
       T("Santa Who?", 2000, ".mp4"), "Santa Who · 2000.mp4")
    # The correction the first draft needed: Windows eats a trailing dot on a
    # FILENAME, and a title here is never at the end of one.
    eq("a trailing dot is kept — the year follows it",
       T("Sherlock Jr.", 1924, ".mp4"), "Sherlock Jr. · 1924.mp4")
    eq("but a trailing space is not",
       T("Waiting ", 2000, ".mp4"), "Waiting · 2000.mp4")
    eq("runs of space collapse",
       T("A  Weird   Name", 2001, ".mkv"), "A Weird Name · 2001.mkv")
    # `WALL·E` has no spaces round its dot, so it cannot be read as the house
    # separator and it keeps it.
    eq("a bare · survives", T("WALL·E", 2008, ".mp4"), "WALL·E · 2008.mp4")
    eq("a spaced one does not",
       T("Fast · Furious", 2001, ".mp4"), "Fast - Furious · 2001.mp4")
    eq("a name Windows reserves is escaped", T("CON", 1999, ".mkv"),
       "CON_ · 1999.mkv")
    eq("no year, no separator", T("Untitled", None, ".mkv"), "Untitled.mkv")
    eq("no title, no name", T("", 1999, ".mkv"), "")

    # **The invariant.**  This module writes names; `parse` reads them.  If the
    # two ever disagree, every file this renames stops matching the title it
    # was renamed for — the worst failure available to this feature, and a
    # silent one until the next Match.
    hard = ["2001: A Space Odyssey", "Godzilla: King of the Monsters!", "50/50",
            "Face/Off", "Sherlock Jr.", "Super Mario Bros.", "Monsters, Inc.",
            "Emma.", "Your Name.", "When Harry Met Sally...", "WALL·E",
            "Thunderbolts*", "Totally F***ed Up", "Alien³", "Rocky II",
            "Who's Afraid of Virginia Woolf?", "Léon: The Professional",
            "Star Wars: Episode IV - A New Hope", "V/H/S/Beyond", "6/45",
            "Naked Gun 33 1/3: The Final Insult", "Fahrenheit 9/11",
            "Dr. Strangelove or: How I Learned to Stop Worrying and Love the Bomb",
            "The Man from U.N.C.L.E.", "Adaptation."]
    broken = []
    for title in hard:
        guess = match_parse.parse_path(T(title, 1999, ".mkv"))
        if (guess.norm_title != match_parse.normalise(title)
                or guess.year != 1999):
            broken.append(title)
    check("every name it writes parses back to the title it was written from",
          not broken, "%d of %d failed: %s" % (len(broken), len(hard), broken[:3]))

    C = match_filename.classify_change
    eq("a colon added is punctuation",
       C("2001 A Space Odyssey · 1968.mp4", "2001 - A Space Odyssey · 1968.mp4"),
       "punctuation only")
    eq("an accent restored is its own class",
       C("Leon · 1994.mp4", "Léon · 1994.mp4"), "accents")
    eq("both at once says both",
       C("Leon The Professional · 1994.mp4", "Léon - The Professional · 1994.mp4"),
       "accents and punctuation")
    eq("a word gained is a word",
       C("Highlander IV Endgame · 2000.mp4", "Highlander - Endgame · 2000.mp4"),
       "a word or two")
    eq("and a rewrite is a different title",
       C("Mulholland Dr · 1999.mp4", "Mulholland Drive · 2001.mp4"),
       "a different title")

    segments = match_filename.diff_segments("50 50 · 2011.mp4", "50-50 · 2011.mp4")
    eq("the changed run is the one marked",
       [text for text, changed in segments if changed], ["-"])
    eq("and the rest is not",
       "".join(text for text, _ in segments), "50-50 · 2011.mp4")


def check_tv_filenames() -> None:
    """`filename.py`'s television half — the shapes, the fields, the classes."""
    print("match.filename — television")
    F = match_filename
    eq("the episode shape",
       F.episode_filename("One Piece", 1999, 20, 1000,
                          "Overwhelming Strength! The Straw Hats Come Together!",
                          ".mkv"),
       "One Piece · 1999 - S20E1000 - Overwhelming Strength! The Straw Hats "
       "Come Together!.mkv")
    eq("no episode title, no dangling dash",
       F.episode_filename("Show", 2001, 1, 2, "", ".mkv"), "Show · 2001 - S01E02.mkv")
    eq("a double episode writes both numbers",
       F.episode_filename("2 Broke Girls", 2011, 6, 1, "And the Two Openings", ".mkv",
                          episode_end=2),
       "2 Broke Girls · 2011 - S06E01E02 - And the Two Openings.mkv")
    eq("a segment keeps its letter",
       F.episode_filename("Regular Show", 2010, 3, 4, "In the House", ".mkv", segment="a"),
       "Regular Show · 2010 - S03E04a - In the House.mkv")
    eq("a part and a variant go last, in that order",
       F.episode_filename("Ulysses 31", 1981, 1, 5, "The Eternal Punishment", ".mkv",
                          part=1, variant="Uncropped 480p"),
       "Ulysses 31 · 1981 - S01E05 - The Eternal Punishment - Part 1 [Uncropped 480p].mkv")
    eq("the season folder keeps its arc",
       F.season_folder_name("One Piece", 1999, 6, "Sky Island ~ Skypiea, The Golden Bell"),
       "One Piece · 1999 - Season 06 - Sky Island ~ Skypiea, The Golden Bell")
    eq("season zero is the extras folder",
       F.season_folder_name("Grimm", 2011, 0), "Grimm · 2011 - Season 00")
    eq("an arc is what follows the season word",
       F.arc_of_folder("Season 20 - Wano Country"), "Wano Country")
    eq("a bracketed year is not an arc", F.arc_of_folder("Season 2 (1986)"), "")
    eq("a release tail is not an arc",
       F.arc_of_folder("The.Adventures.of.Tintin.S03.1080p.BluRay.REMUX"), "")
    eq("a house-format folder has none",
       F.arc_of_folder("Breaking Bad · 2008 - Season 05"), "")
    eq("the series' own words are not an arc",
       F.arc_of_folder("s3-) Sailor Moon S", "Sailor Moon"), "S")
    eq("a sub-series folder's leftover is",
       F.arc_of_folder("Sword Art Online - Alicization · 2018", "Sword Art Online"),
       "Alicization")
    eq("and the title's own marks go with it",
       F.arc_of_folder("Haikyuu!! To The Top · 2020", "Haikyuu!!"), "To The Top")
    eq("a roman numeral alone is not an arc",
       F.arc_of_folder("Sword Art Online II · 2014", "Sword Art Online"), "")
    eq("a release bracket goes, the arc before it stays",
       F.arc_of_folder("Season 10 - Diamond And Pearl Episodes (480p DVD Rips)", "Pokémon"),
       "Diamond And Pearl")
    eq("a variant is where the household kept the copy",
       F.variant_tag("Episode 001-206 Uncropped (480p)",
                     "[Anime Time] One Piece - 0063 - A Promise", "One Piece"),
       "Uncropped 480p")
    eq("or the release bracket in its own name",
       F.variant_tag("", "Star Wars (EWOKS) - S02 E14-E15 - Prow Beaten (1080p - DSNP Web-DL)",
                     "Star Wars: Ewoks"),
       "1080p DSNP Web-DL")
    eq("a two-part story is named once",
       F.double_title("And the Two Openings: Part One", "And the Two Openings: Part Two"),
       "And the Two Openings")
    eq("two stories are joined",
       F.double_title("Brown Shag Carpet", "White Orchids"), "Brown Shag Carpet & White Orchids")
    check("a title key sees through slashes, ands and part numbers",
          F.title_key("Prow Beaten/Baga's Rival") == F.title_key("Prow Beaten and Baga's Rival")
          and F.title_key("The Crab with the Golden Claws: Part 1")
          == F.title_key("The Crab with the Golden Claws")
          and F.title_key("-30-") == F.title_key("30"))

    S = F.split_episode_name
    got = S("One Piece · 1999 - S20E1000 - Overwhelming Strength!")
    eq("the three fields", (got["prefix"], got["code"], got["tail"], got["season"], got["episode"]),
       ("One Piece · 1999", "S20E1000", "Overwhelming Strength!", 20, 1000))
    check("a double episode is recognised, three ways, with its second number",
          S("Ewoks - S02E03E04 - X")["episode_end"] == 4
          and S("Ewoks - S02 E14-E15 - X")["episode_end"] == 15
          and S("Show S01E01-02 X")["episode_end"] == 2)
    check("but a number after the title dash is not one",
          not S("American Dad! · 2005 - S06E01 - 100 A.D")["double"]
          and not S("Chernobyl · 2019 - S01E01 - 1 23 45")["double"])
    eq("a segment letter is read", S("Regular Show · 2010 - S03E04a - In the House")["segment"], "a")
    got = S("Ulysses 31 S01E07 The Eternal Punishment (1)")
    eq("a trailing (1) is a part, not a tag", (got["part"], got["tail"]),
       (1, "The Eternal Punishment"))
    got = S("01. The Evil Spirit (2000)")
    eq("an ordinal in front is a code with no prefix and the title after it",
       (got["prefix"], got["episode"], got["tail"]), ("", 1, "The Evil Spirit"))
    eq("a release tag is not an episode title",
       S("Yakitate!! Japan.E01-[NAFT]")["tail"], "")
    eq("a bracketed phrase is", S("Trigun - 001 - H.T. [Creditless Opening]")["tail"],
       "H.T. [Creditless Opening]")
    eq("a bare number is an episode with no season",
       (S("[drgn] Sailor Moon R - 05")["season"], S("[drgn] Sailor Moon R - 05")["episode"]),
       (None, 5))
    eq("a name with no code keeps what it says beyond the series' words",
       F.fallback_tail("[Anime Time] One Piece Movie 03 (2002) - Chopper's Kingdom", "One Piece"),
       "Movie 03 - Chopper's Kingdom")

    C = F.classify_tv_change
    eq("a comma in the episode title is punctuation",
       C("Yellowstone · 2018 - S01E08 - The Unravelling Part 1",
         "Yellowstone · 2018 - S01E08 - The Unravelling, Part 1", 1, 8),
       "punctuation only")
    eq("a season that moved is its own class",
       C("Haikyuu!! To The Top · 2020 - S01E01", "Haikyuu!! · 2014 - S04E01 - Introductions", 4, 1),
       "the season would change")
    eq("a double read as one episode is a code change",
       C("Ewoks · 1985 - S02E03E04 - The Raich", "Ewoks · 1985 - S02E03 - The Raich", 2, 3),
       "the episode code would change")
    eq("a double kept as a double is not",
       C("Lost · 2004 - S06E01E02 - LA X Part 1", "Lost · 2004 - S06E01E02 - LA X", 6, 1),
       "the episode title differs")
    eq("an episode number that moved is a code change",
       C("Ewoks - S02 E14-E15 - Prow Beaten", "Star Wars - Ewoks · 1985 - S02E09 - Prow Beaten", 2, 9),
       "the episode code would change")
    eq("a target with no title where the name had one is held",
       C("Show · 2001 - S01E02 - A Title", "Show · 2001 - S01E02", 1, 2),
       "a title would be lost")
    eq("another show's name in front is alarming",
       C("Fantasy Island · 1977 - S01E01 - Pilot", "Fantasy Island · 2021 - S01E01 - Hungry", 1, 1),
       "a different series name")
    eq("a release tag in front is the prefix class, not another show",
       C("Yakitate!! Japan.E01-[NAFT]", "Yakitate!! Japan · 2004 - S01E01 - Kitazo!!", 1, 1),
       "the series prefix")
    eq("and so is an arc letter",
       C("[drgn] Sailor Moon R - 05", "Sailor Moon · 1992 - S02E05 - Title", 2, 5),
       "the series prefix")
    eq("and so is nothing at all",
       C("01. The Evil Spirit (2000)", "Jojo's Bizarre Adventure · 1993 - S00E01 - The Evil Spirit", 0, 1),
       "the series prefix")
    eq("but a word left over is another show",
       C("[drgn] Sailor Moon Crystal - 14", "Sailor Moon · 1992 - S01E14 - Title", 1, 14),
       "a different series name")
    eq("the same letters with the spaces elsewhere are this show",
       C("ReZERO - S00E01 - Break Time", "Re - Zero - Starting Life in Another World · 2016 - S00E01 - Break Time", 0, 1),
       "the series prefix")
    eq("a title gained with the same prefix",
       C("Show · 2001 - S01E02", "Show · 2001 - S01E02 - Title", 1, 2),
       "the episode title would be added")
    eq("a title corrected",
       C("Regular Show · 2010 - S04E03 - Starter Pack",
         "Regular Show · 2010 - S04E03 - Terror Tales of the Park II", 4, 3),
       "the episode title differs")
    check("every class the code can name is in the order, and the held ones lead",
          set(F.TV_HELD) <= set(F.TV_CHANGE_ORDER)
          and set(F.TV_TICKED_BY_DEFAULT) <= set(F.TV_CHANGE_ORDER)
          and all(F.TV_CHANGE_ORDER.index(k) < 4 for k in F.TV_HELD))


def _tv_sandbox(folder: Path):
    """A television library on disk, with the shapes §23b has to handle, and
    a four-row catalogue for the questions the library cannot answer alone."""
    tv = folder / "TV Archive"
    films = folder / "Film Archive"
    tv.mkdir(parents=True, exist_ok=True)
    films.mkdir(parents=True, exist_ok=True)
    # file_id, root, rel_path, tconst, kind, title, year, role, season, ep, ep_title, minutes, size
    rows = [
        (1, "r2", "Star Wars Ewoks · 1985/Season 2 (1986)/Star Wars Ewoks · 1985 - S02E03 - The Raich.mp4",
         "tt1", "tv", "Star Wars: Ewoks", 1985, "episode", 2, 3, "The Raich", 23.5, 1000),
        (2, "r2", "Star Wars Ewoks · 1985/Season 2 (1986)/Star Wars Ewoks · 1985 - S02E05E06 - Two.mp4",
         "tt1", "tv", "Star Wars: Ewoks", 1985, "episode", 2, 5, "Two", 23.5, 1000),
        (3, "r2", "Yellowstone · 2018/Yellowstone · 2018 - Season 01/Yellowstone · 2018 - S01E08 - The Unravelling Part 1.mp4",
         "tt2", "tv", "Yellowstone", 2018, "episode", 1, 8, "The Unravelling, Part 1", 60, 1000),
        (4, "r2", "Yellowstone · 2018/Yellowstone · 2018 - Season 01/Yellowstone · 2018 - S01E09.mp4",
         "tt2", "tv", "Yellowstone", 2018, "episode", 1, 9, "The Unravelling, Part 2", 60, 1000),
        (5, "r2", "Yellowstone · 2018/Yellowstone · 2018 - Extras/Yellowstone · 2018 - Making Of.mp4",
         "tt2", "tv", "Yellowstone", 2018, "extra", None, None, None, 10, 1000),
        (6, "r2", "Yellowstone · 2018/Yellowstone · 2018 - Season 01/Yellowstone · 2018 - S01E08 - The Unravelling Part 1 (4k).mp4",
         "tt2", "tv", "Yellowstone", 2018, "episode", 1, 8, "The Unravelling, Part 1", 60, 4000),
        (7, "r2", "Yakitate Japan/Yakitate!! Japan.E01-[NAFT].mkv",
         "tt3", "tv", "Yakitate!! Japan", 2004, "episode", 1, 1, "Kitazo!!", 24, 1000),
        (8, "r2", "One Piece/Movies/One Piece Movie 01.mkv",
         "tt4", "movie", "One Piece: The Movie", 2000, "main", None, None, None, 50, 1000),
        (9, "r2", "One Piece/Movies/One Piece Movie 02.mkv",
         "tt5", "movie", "One Piece: Clockwork Island Adventure", 2001, "main", None, None, None, 55, 1001),
        (10, "r1", "One Piece - Clockwork Island Adventure · 2001.mkv",
         "tt5", "movie", "One Piece: Clockwork Island Adventure", 2001, "main", None, None, None, 55, 1000),
        (11, "r2", "Haikyuu!! To The Top · 2020/Season 01/Haikyuu!! To The Top · 2020 - S01E01.mkv",
         "tt6", "tv", "Haikyuu!!", 2014, "episode", 4, 1, "Introductions", 24, 1000),
        (12, "r2", "One Piece/Season 01 - East Blue/One Piece · 1999 - S01E01 - I'm Luffy!.mkv",
         "tt7", "tv", "One Piece", 1999, "episode", 1, 1, "I'm Luffy!", 24, 1000),
        # the household's season 2 on a catalogue that numbers straight through
        (29, "r2", "One Piece/Season 02 - Grand Line/One Piece · 1999 - S02E63 - A Promise.mkv",
         "tt7", "tv", "One Piece", 1999, "episode", 2, 63, "A Promise", 24, 1000),
        (30, "r2", "One Piece/Episode 001-206 Uncropped (480p)/[Anime Time] One Piece - 0063 - A Promise.mkv",
         "tt7", "tv", "One Piece", 1999, "episode", 1, 63, "A Promise", 24, 900),
        # a household that restarts at 1 on a catalogue with one season
        (31, "r2", "Bee and PuppyCat · 2013/Bee and PuppyCat · 2013 - Season 01/Bee and PuppyCat · 2013 - S01E01 - Food.mkv",
         "tt16", "tv", "Bee and PuppyCat", 2013, "episode", 1, 1, "Food", 6, 1000),
        (32, "r2", "Bee and PuppyCat · 2013/Bee and PuppyCat · 2013 - Season 02/Bee and PuppyCat · 2013 - s02e01.mkv",
         "tt16", "tv", "Bee and PuppyCat", 2013, "episode", 2, 1, None, 27, 1000),
        # a film that is already in the film archive, byte for byte
        (13, "r2", "One Piece/Movies/One Piece Movie 03.mkv",
         "tt13", "movie", "One Piece: Dead End Adventure", 2003, "main", None, None, None, 55, 7777),
        (14, "r1", "One Piece - Dead End Adventure · 2003.mkv",
         "tt13", "movie", "One Piece: Dead End Adventure", 2003, "main", None, None, None, 55, 7777),
        # two series in one folder: both move out
        (15, "r2", "Sailor Moon/1-) Original/s1-) Sailor Moon/[drgn] Sailor Moon - 01.mkv",
         "tt8", "tv", "Sailor Moon", 1992, "episode", 1, 1, "The Crybaby", 24, 1000),
        (16, "r2", "Sailor Moon/1-) Original/s1-) Sailor Moon/OP & END.mkv",
         "tt8", "tv", "Sailor Moon", 1992, "extra", 1, None, None, 3, 1000),
        (17, "r2", "Sailor Moon/1-) Original/s3-) Sailor Moon S/OP & END.mkv",
         "tt8", "tv", "Sailor Moon", 1992, "extra", 3, None, None, 3, 1000),
        (18, "r2", "Sailor Moon/2-) Crystal/s1 - Dark Kingdom/[drgn] Sailor Moon Crystal - 01.mkv",
         "tt9", "tv", "Sailor Moon Crystal", 2014, "episode", 1, 1, "Act 1", 24, 1000),
        # a Specials folder beside the Season 00 it should be
        (19, "r2", "Lucifer · 2016/Specials/Lucifer · 2016 - S00E01 - Unaired Pilot.mkv",
         "tt10", "tv", "Lucifer", 2016, "episode", 0, 1, "Unaired Pilot", 42, 1000),
        (20, "r2", "Lucifer · 2016/Lucifer · 2016 - Season 00/Season 1 - Gag Reel.mkv",
         "tt10", "tv", "Lucifer", 2016, "extra", 3, None, None, 5, 1000),
        (21, "r2", "Lucifer · 2016/Lucifer · 2016 - Season 01/Lucifer · 2016 - S01E01 - Pilot.mkv",
         "tt10", "tv", "Lucifer", 2016, "episode", 1, 1, "Pilot", 42, 1000),
        # a title lost to the log, and a real double
        (22, "r2", "Jojo OVA/Jojo's Bizarre Adventure · 1993 - S00E01.mkv",
         "tt11", "tv", "Jojo's Bizarre Adventure", 1993, "episode", 0, 1, None, 30, 1000),
        (23, "r2", "Lost · 2004/Lost · 2004 - Season 06/Lost · 2004 - S06E01E02 - LA X Part 1.mkv",
         "tt12", "tv", "Lost", 2004, "episode", 6, 1, "LA X: Part 1", 84, 1000),
        (24, "r2", "Lost · 2004/Lost · 2004 - Season 06/Lost · 2004 - S06E03 - What Kate Does.mkv",
         "tt12", "tv", "Lost", 2004, "episode", 6, 3, "What Kate Does", 43, 1000),
        # a double the catalogue's broadcast-slot runtimes (60 + 60) cannot confirm at 85 min;
        # the season's other files, at 42, can
        (33, "r2", "The Mentalist · 2008/The Mentalist · 2008 - Season 03/The Mentalist · 2008 - S03E23E24 - Strawberries and Cream Part 1.mkv",
         "tt17", "tv", "The Mentalist", 2008, "episode", 3, 23, "Strawberries and Cream: Part 1", 85, 1000),
        (34, "r2", "The Mentalist · 2008/The Mentalist · 2008 - Season 03/The Mentalist · 2008 - S03E22 - Rhapsody in Red.mkv",
         "tt17", "tv", "The Mentalist", 2008, "episode", 3, 22, "Rhapsody in Red", 42, 1000),
        (35, "r2", "The Mentalist · 2008/The Mentalist · 2008 - Season 03/The Mentalist · 2008 - S03E21 - Like a Redheaded Stepchild.mkv",
         "tt17", "tv", "The Mentalist", 2008, "episode", 3, 21, "Like a Redheaded Stepchild", 43, 1000),
        # halves of an episode the library holds whole
        (25, "r2", "Ulysses 31 · 1981/Ulysses 31 · 1981 - Season 01/Ulysses 31 · 1981 - S01E05 - The Eternal Punishment.mkv",
         "tt14", "tv", "Ulysses 31", 1981, "episode", 1, 5, "The Eternal Punishment", 24, 1000),
        (26, "r2", "Ulysses 31 · 1981/Ulysses 31 S01E07 The Eternal Punishment (1).mkv",
         "tt14", "tv", "Ulysses 31", 1981, "episode", 1, 7, "Mutiny on Board", 10, 1000),
        # two halves of one numbered episode, each with its own name
        (27, "r2", "Regular Show · 2010/Regular Show · 2010 - Season 03/Regular Show · 2010 - S03E04a - In the House.mkv",
         "tt15", "tv", "Regular Show", 2010, "episode", 3, 4, "Terror Tales of the Park", 11, 1000),
        (28, "r2", "Regular Show · 2010/Regular Show · 2010 - Season 03/Regular Show · 2010 - S03E04b - Death Metal Crash Pit.mkv",
         "tt15", "tv", "Regular Show", 2010, "episode", 3, 4, "Terror Tales of the Park", 11, 1000),
    ]
    loc = sqlite3.connect(str(folder / "local_data.db"))
    loc.executescript(schema.LOCAL_SQL)
    loc.executescript(schema.LOCAL_INDEX_SQL)
    loc.execute("INSERT INTO local_root (root_id, root_path, root_label, reachability)"
                " VALUES ('r2', ?, 'TV Archive', 'ok')", (str(tv),))
    loc.execute("INSERT INTO local_root (root_id, root_path, root_label, reachability)"
                " VALUES ('r1', ?, 'Film Archive', 'ok')", (str(films),))
    lib = sqlite3.connect(str(folder / "matched_data.db"))
    lib.executescript(schema.MATCHED_SQL)
    for (fid, root, rel, tconst, kind, title, year, role, season, ep, ep_title,
         minutes, size) in rows:
        base = tv if root == "r2" else films
        path = base.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * (size // 1000))
        name = rel.split("/")[-1]
        loc.execute(
            "INSERT INTO local_file (file_id, root_id, rel_path, file_name, file_ext,"
            " presence, probe_status, size_bytes, resolution_class, duration_s)"
            " VALUES (?,?,?,?,?,'present','ok',?,'1080p',?)",
            (fid, root, rel, name, os.path.splitext(name)[1], size, minutes * 60))
        if lib.execute("SELECT 1 FROM matched_title WHERE tconst = ?",
                       (tconst,)).fetchone() is None:
            lib.execute("INSERT INTO matched_title (tconst, media_kind, title_text,"
                        " year) VALUES (?,?,?,?)", (tconst, kind, title, year))
        lib.execute("INSERT INTO matched_title_file (tconst, file_id, file_role,"
                    " season_number, episode_number, episode_title)"
                    " VALUES (?,?,?,?,?,?)", (tconst, fid, role, season, ep, ep_title))
    # the identical film copies must be identical on disk too
    (films / "One Piece - Dead End Adventure · 2003.mkv").write_bytes(b"x" * 7)
    (tv / "One Piece" / "Movies" / "One Piece Movie 03.mkv").write_bytes(b"x" * 7)
    lib.execute("INSERT INTO matched_pin (pin_scope, pin_key, tconst, pin_season)"
                " VALUES ('folder', 'r2/Haikyuu!! To The Top · 2020', 'tt6', 4)")
    lib.execute("INSERT INTO matched_pin (pin_scope, pin_key, tconst)"
                " VALUES ('folder', 'r2/Star Wars Ewoks · 1985/Season 2 (1986)', 'tt1')")
    lib.execute("INSERT INTO matched_pin (pin_scope, pin_key, tconst)"
                " VALUES ('folder', 'r2/Sailor Moon/1-) Original', 'tt8')")
    lib.execute("INSERT INTO matched_meta (meta_key, meta_value)"
                " VALUES ('built_at','2026-09-04T00:00:00Z')")
    # what the JoJo file was called before a press took its title
    loc.executescript(schema.LOCAL_SQL)
    loc.execute("INSERT INTO local_rename (batch_id, file_id, root_id, old_rel_path,"
                " new_rel_path, renamed_at) VALUES ('old', 22, 'r2',"
                " 'Jojo OVA/01. The Evil Spirit (2000).mkv',"
                " 'Jojo OVA/Jojo''s Bizarre Adventure · 1993 - S00E01.mkv', '2026-09-04T04:00:00Z')")
    loc.commit(); loc.close(); lib.commit(); lib.close()
    # a catalogue of just the episodes the questions need
    cat = sqlite3.connect(str(folder / "online_data.db"))
    cat.executescript(
        "CREATE TABLE title_episode (tconst TEXT PRIMARY KEY, parent_tconst TEXT,"
        " season_number INTEGER, episode_number INTEGER);"
        "CREATE TABLE title (tconst TEXT PRIMARY KEY, primary_title TEXT,"
        " runtime_minutes INTEGER);")
    episodes = [
        ("e1", "tt1", 2, 3, "The Raich", 23), ("e2", "tt1", 2, 5, "Two", 23),
        ("e3", "tt1", 2, 6, "Six", 23),
        ("e4", "tt12", 6, 1, "LA X: Part 1", 41), ("e5", "tt12", 6, 2, "LA X: Part 2", 43),
        ("e6", "tt12", 6, 3, "What Kate Does", 43),
        ("e7", "tt14", 1, 5, "The Eternal Punishment", 24),
        ("e8", "tt14", 1, 7, "Mutiny on Board", 24),
        ("e9", "tt15", 3, 4, "Terror Tales of the Park", 22),
        ("e10", "tt7", 1, 1, "I'm Luffy!", 24), ("e11", "tt7", 1, 63, "A Promise", 24),
        ("e12", "tt16", 1, 1, "Food", 6),
        ("e13", "tt17", 3, 21, "Like a Redheaded Stepchild", 60),
        ("e14", "tt17", 3, 22, "Rhapsody in Red", 60),
        ("e15", "tt17", 3, 23, "Strawberries and Cream: Part 1", 60),
        ("e16", "tt17", 3, 24, "Strawberries and Cream: Part 2", 60),
    ]
    for tc, parent, s, e, name, run in episodes:
        cat.execute("INSERT INTO title_episode VALUES (?,?,?,?)", (tc, parent, s, e))
        cat.execute("INSERT INTO title VALUES (?,?,?)", (tc, name, run))
    cat.commit(); cat.close()
    return tv, films


def check_tidy_tv(tmp: Path) -> None:
    """§23b end to end on real files: the read, the press, the undo."""
    print("tidy_names — television, on disk")
    from ..tidy_names import TidyNames, TidyTv, HELD

    tmp.mkdir(parents=True, exist_ok=True)
    tv_root, film_root = _tv_sandbox(tmp)
    tidy = TidyNames(tmp)
    tv = TidyTv(tidy)
    changes = tv.changes()
    check("the read works", tidy.available() and not tidy.error(), tidy.error())
    by_kind = {}
    for c in changes:
        by_kind.setdefault(c.change_kind, []).append(c)
    kinds = [k for k in match_filename.TV_CHANGE_ORDER if k in by_kind]
    check("worst first: the held classes lead",
          kinds[:2] == ["two copies, one name", "two files, one episode"], kinds)

    def one(pred):
        found = [c for c in changes if pred(c)]
        return found[0] if len(found) == 1 else None

    held = {c.old_rel for c in changes if c.held}
    copy = one(lambda c: c.old_rel.endswith("(4k).mp4"))
    check("a second copy of an episode is tagged with what its name said",
          copy is not None and copy.change_kind == "a copy gets a variant tag"
          and copy.target_name == "Yellowstone · 2018 - S01E08 - The Unravelling, Part 1 [4k].mp4"
          and not copy.ticked, copy and copy.target_name)
    first = one(lambda c: c.old_rel.endswith("The Unravelling Part 1.mp4"))
    check("and the primary keeps the plain name, ticked",
          first is not None and first.change_kind == "punctuation only" and first.ticked)
    half = one(lambda c: c.old_rel.endswith("Punishment (1).mkv"))
    check("a half beside the whole episode is held, named for the episode its title says",
          half is not None and half.held and half.change_kind == "two files, one episode"
          and half.target_name.endswith("S01E05 - The Eternal Punishment - Part 1.mkv"),
          half and half.target_name)
    check("and the whole one, already named right, is not listed",
          not any(c.old_rel.endswith("S01E05 - The Eternal Punishment.mkv") for c in changes))
    check("two segments of one episode are not a collision",
          not any("S03E04" in h for h in held)
          and not any(c.old_rel.endswith("In the House.mkv") for c in changes))
    ewok = one(lambda c: "S02E05E06" in c.old_rel)
    check("a double the catalogue calls one episode becomes that episode, with why",
          ewok is not None and ewok.change_kind == "the episode code would change"
          and ewok.target_name == "Star Wars - Ewoks · 1985 - S02E05 - Two.mp4"
          and "one episode" in ewok.reason and not ewok.ticked, ewok and ewok.reason)
    lost = one(lambda c: "S06E01E02" in c.old_rel)
    check("a double the catalogue confirms keeps both numbers and the story's name",
          lost is not None and lost.target_name == "Lost · 2004 - S06E01E02 - LA X.mkv"
          and "two episodes" in lost.reason, lost and lost.target_name)
    ment = one(lambda c: "S03E23E24" in c.old_rel)
    check("a double the runtimes cannot confirm is settled by the season's own files, in minutes",
          ment is not None and ment.target_name == "The Mentalist · 2008 - S03E23E24 - Strawberries and Cream.mkv"
          and "two episodes" in ment.reason, ment and (ment.target_name, ment.reason))
    check("a film whose name the film archive already holds, at another size, is held",
          any(c.old_rel.endswith("Movie 02.mkv") and c.change_kind == HELD
              for c in changes))
    same = one(lambda c: c.old_rel.endswith("Movie 03.mkv"))
    check("an identical copy already in the film archive is a removal, unticked",
          same is not None and same.change_kind == "already in the film archive"
          and same.removes and not same.ticked, same and same.change_kind)
    film = next(c for c in changes if c.old_rel.endswith("Movie 01.mkv"))
    check("a film leaves the series folder for the film archive, film-shaped",
          film.change_kind == "films leave the series folder"
          and film.new_root_id == "r1"
          and film.new_rel == "One Piece - The Movie · 2000.mkv"
          and not film.ticked)
    series = [c for c in changes if c.change_kind == "the series would be renamed"]
    check("the series folder row is one row, unticked, counting its files",
          any(c.old_rel == "Star Wars Ewoks · 1985"
              and c.new_rel == "Star Wars - Ewoks · 1985"
              and c.file_count == 2 and not c.ticked for c in series))
    check("a pinned series folder is renamed like any other -- a pin is a match, not a name",
          any(c.old_rel == "Haikyuu!! To The Top · 2020" and c.new_rel == "Haikyuu!! · 2014"
              for c in series))
    check("a series folder another title's file only passes through is renamed",
          any(c.old_rel == "One Piece" and c.new_rel == "One Piece · 1999" for c in series))
    season = one(lambda c: c.scope == "folder" and c.old_rel.endswith("Season 2 (1986)"))
    check("a pinned season folder is renamed too, and the bracketed year is not an arc",
          season is not None and season.new_rel == "Star Wars Ewoks · 1985/Star Wars - Ewoks · 1985 - Season 02",
          season and season.new_rel)
    top = one(lambda c: c.scope == "folder" and c.old_rel.endswith("/Season 01") and c.tconst == "tt6")
    check("an arc in the series folder's name moves to the season folder that keeps it",
          top is not None and top.new_rel.endswith("Haikyuu!! · 2014 - Season 04 - To The Top"),
          top and top.new_rel)
    moved = next(c for c in changes if c.change_kind == "the season would change")
    check("a re-derived season carries its reason",
          moved.new_rel.endswith("Haikyuu!! · 2014 - S04E01 - Introductions.mkv")
          and "season 4" in moved.reason and not moved.ticked, moved.reason)
    extra = next(c for c in changes if c.change_kind == "extras to Season 00"
                 and c.scope == "file" and c.tconst == "tt2")
    check("an extra moves to Season 00 with its name unchanged",
          extra.new_rel == "Yellowstone · 2018/Yellowstone · 2018 - Season 00/"
                           "Yellowstone · 2018 - Making Of.mp4"
          and not extra.ticked)
    check("and the folder it needs is one create row",
          sum(1 for c in changes if c.scope == "create"
              and c.new_rel == "Yellowstone · 2018/Yellowstone · 2018 - Season 00") == 1)
    loose = next(c for c in changes if c.old_rel.endswith("E01-[NAFT].mkv"))
    check("a loose episode goes into a season folder that is created",
          loose.change_kind == "episodes into a season folder"
          and loose.new_rel == "Yakitate Japan/Yakitate!! Japan · 2004 - Season 01/"
                               "Yakitate!! Japan · 2004 - S01E01 - Kitazo!!.mkv")
    added = next(c for c in changes if c.old_rel.endswith("S01E09.mp4"))
    check("a title the library has is added, ticked",
          added.change_kind == "the episode title would be added" and added.ticked
          and added.target_name == "Yellowstone · 2018 - S01E09 - The Unravelling, Part 2.mp4")
    check("the correctly named episode is not in the list",
          not any(c.old_rel.endswith("I'm Luffy!.mkv") for c in changes))
    sm = one(lambda c: c.old_rel.endswith("[drgn] Sailor Moon - 01.mkv"))
    check("a series in a shared folder moves out into its own, season by season",
          sm is not None and sm.change_kind == "a series gets its own folder"
          and sm.new_rel == "Sailor Moon · 1992/Sailor Moon · 1992 - Season 01/"
                            "Sailor Moon · 1992 - S01E01 - The Crybaby.mkv"
          and not sm.ticked, sm and sm.new_rel)
    crystal = one(lambda c: c.old_rel.endswith("Sailor Moon Crystal - 01.mkv"))
    check("and so does the other one, keeping its arc",
          crystal is not None
          and crystal.new_rel == "Sailor Moon Crystal · 2014/Sailor Moon Crystal · 2014"
                                 " - Season 01 - Dark Kingdom/Sailor Moon Crystal · 2014"
                                 " - S01E01 - Act 1.mkv", crystal and crystal.new_rel)
    unc = one(lambda c: c.old_rel.endswith("0063 - A Promise.mkv"))
    check("on a catalogue that numbers straight through, a copy takes the primary's season and folder",
          unc is not None and unc.change_kind == "a copy gets a variant tag"
          and unc.new_rel == "One Piece/Season 02 - Grand Line/One Piece · 1999 - S02E63 - A Promise [Uncropped 480p].mkv",
          unc and (unc.change_kind, unc.new_rel))
    bee = one(lambda c: c.old_rel.endswith("s02e01.mkv"))
    check("but a household whose seasons restart at 1 is not read that way",
          bee is not None and bee.change_kind == "punctuation only"
          and bee.target_name == "Bee and PuppyCat · 2013 - S02E01.mkv"
          and not any(c.old_rel.endswith("S01E01 - Food.mkv") for c in changes),
          bee and bee.change_kind)
    check("their new series folders are create rows",
          {c.new_rel for c in changes if c.scope == "create"} >= {
              "Sailor Moon · 1992", "Sailor Moon Crystal · 2014",
              "Sailor Moon · 1992/Sailor Moon · 1992 - Season 00"})
    ops = sorted(c.target_name for c in changes if c.old_rel.endswith("OP & END.mkv"))
    eq("extras from two seasons with one name gain their season",
       ops, ["Season 01 - OP & END.mkv", "Season 03 - OP & END.mkv"])
    merged = one(lambda c: c.old_rel.endswith("Unaired Pilot.mkv"))
    check("a Specials folder beside Season 00 is merged into it",
          merged is not None and merged.change_kind == "a season folder would be merged"
          and merged.new_rel == "Lucifer · 2016/Lucifer · 2016 - Season 00/"
                                "Lucifer · 2016 - S00E01 - Unaired Pilot.mkv", merged and merged.new_rel)
    check("an extra with a season word already in front is left as it is",
          not any(c.old_rel.endswith("Gag Reel.mkv") for c in changes))
    jojo = one(lambda c: c.old_rel.endswith("S00E01.mkv"))
    check("a title lost to an earlier press comes back from the rename log",
          jojo is not None and jojo.target_name == "Jojo's Bizarre Adventure · 1993 - S00E01 - The Evil Spirit.mkv"
          and jojo.change_kind == "episodes into a season folder"
          and "log" in jojo.reason, jojo and (jojo.target_name, jojo.change_kind, jojo.reason))
    check("nothing has a folder create for a held file",
          not any(c.scope == "create" and c.new_rel.startswith("Ulysses") for c in changes))

    # ---- the press: everything not held, moves and folders included.  A
    # held row is ticked ON PURPOSE: the press must refuse it regardless.
    for c in changes:
        c.ticked = True
    result = tv.apply(changes)
    check("a held row is never applied, ticked or not",
          (tv_root / "One Piece · 1999" / "Movies" / "One Piece Movie 02.mkv").exists()
          and (tv_root / "Ulysses 31 · 1981" / "Ulysses 31 S01E07 The Eternal Punishment (1).mkv").exists())
    check("nothing was skipped", result["skipped"] == 0, str(result["reasons"][:3]))
    check("it created, moved, renamed, removed and renamed folders",
          result["created"] >= 5 and result["folders"] >= 3
          and result["moved"] >= 6 and result["renamed"] >= 2
          and result["removed"] == 1, str(result))
    check("the film is in the film archive",
          (film_root / "One Piece - The Movie · 2000.mkv").exists()
          and not (tv_root / "One Piece" / "Movies" / "One Piece Movie 01.mkv").exists())
    check("the identical copy's source is gone and the copy is not",
          not (tv_root / "One Piece" / "Movies" / "One Piece Movie 03.mkv").exists()
          and (film_root / "One Piece - Dead End Adventure · 2003.mkv").exists())
    check("the series folder was renamed last, with its season folder inside",
          (tv_root / "Star Wars - Ewoks · 1985" / "Star Wars - Ewoks · 1985 - Season 02"
           / "Star Wars - Ewoks · 1985 - S02E03 - The Raich.mp4").exists())
    check("the extra is in Season 00",
          (tv_root / "Yellowstone · 2018" / "Yellowstone · 2018 - Season 00"
           / "Yellowstone · 2018 - Making Of.mp4").exists())
    check("the shared folder was emptied and removed, its files in their own series folders",
          not (tv_root / "Sailor Moon").exists()
          and (tv_root / "Sailor Moon · 1992" / "Sailor Moon · 1992 - Season 00"
                / "Season 03 - OP & END.mkv").exists()
          and (tv_root / "Sailor Moon Crystal · 2014"
                / "Sailor Moon Crystal · 2014 - Season 01 - Dark Kingdom"
                / "Sailor Moon Crystal · 2014 - S01E01 - Act 1.mkv").exists(),
          str(result))
    check("the Specials folder was merged away",
          not (tv_root / "Lucifer · 2016" / "Specials").exists()
          and (tv_root / "Lucifer · 2016" / "Lucifer · 2016 - Season 00"
                / "Lucifer · 2016 - S00E01 - Unaired Pilot.mkv").exists())
    check("emptied folders are counted", result["emptied"] >= 4, str(result))
    con = sqlite3.connect(str(tmp / "local_data.db"))
    try:
        rows = dict(con.execute("SELECT file_id, root_id || '/' || rel_path"
                                " FROM local_file").fetchall())
        check("the library follows every file",
              rows[8] == "r1/One Piece - The Movie · 2000.mkv"
              and rows[1] == "r2/Star Wars - Ewoks · 1985/Star Wars - Ewoks · 1985 - Season 02/"
                             "Star Wars - Ewoks · 1985 - S02E03 - The Raich.mp4"
              and rows[5].endswith("Season 00/Yellowstone · 2018 - Making Of.mp4")
              and rows[15] == "r2/Sailor Moon · 1992/Sailor Moon · 1992 - Season 01/"
                              "Sailor Moon · 1992 - S01E01 - The Crybaby.mkv",
              str(rows))
        check("and the held pair was not touched",
              rows[9].endswith("Movie 02.mkv"))
        eq("the removed copy's row is missing, not deleted",
           con.execute("SELECT presence FROM local_file WHERE file_id = 13").fetchone()[0],
           "missing")
    finally:
        con.close()
    lib = sqlite3.connect(str(tmp / "matched_data.db"))
    try:
        keys = {r[0]: r[1] for r in lib.execute("SELECT pin_key, pin_season FROM matched_pin")}
        check("a pin under a renamed folder was re-pointed with it",
              "r2/Star Wars - Ewoks · 1985/Star Wars - Ewoks · 1985 - Season 02" in keys, str(keys))
        check("a pin on a folder the press emptied followed its files to the folder they share",
              "r2/Sailor Moon · 1992" in keys and keys["r2/Sailor Moon · 1992"] is None
              and not any(k.startswith("r2/Sailor Moon/") for k in keys), str(keys))
        check("a season pin on a renamed series folder moved down onto its season folder",
              keys.get("r2/Haikyuu!! · 2014/Haikyuu!! · 2014 - Season 04 - To The Top") == 4
              and "r2/Haikyuu!! · 2014" not in keys, str(keys))
    finally:
        lib.close()

    # ---- undo, backwards.  Something a person dropped into a created folder
    # in the meantime keeps that folder: never recursive.
    batch = tv.last_batch()
    check("the batch is offered", batch is not None and not batch.undone)
    stray = (tv_root / "Yellowstone · 2018" / "Yellowstone · 2018 - Season 00"
             / "somebody's file.txt")
    stray.write_text("x", encoding="utf-8")
    undone = tv.undo_batch(batch.batch_id)
    check("a created folder that is not empty is left, with a reason",
          stray.parent.is_dir()
          and any("not empty" in why for _n, why in undone["reasons"]))
    stray.unlink()
    undone2 = tv.undo_batch(batch.batch_id)
    check("and goes once it is empty",
          undone2["restored"] == 1 and not stray.parent.exists())
    undone["skipped"] -= 1
    check("everything came back", undone["skipped"] == 0
          and (tv_root / "Star Wars Ewoks · 1985" / "Season 2 (1986)"
               / "Star Wars Ewoks · 1985 - S02E03 - The Raich.mp4").exists()
          and (tv_root / "One Piece" / "Movies" / "One Piece Movie 01.mkv").exists()
          and (tv_root / "One Piece" / "Movies" / "One Piece Movie 03.mkv").exists()
          and (tv_root / "Yellowstone · 2018" / "Yellowstone · 2018 - Extras"
               / "Yellowstone · 2018 - Making Of.mp4").exists()
          and (tv_root / "Sailor Moon" / "1-) Original" / "s1-) Sailor Moon"
               / "[drgn] Sailor Moon - 01.mkv").exists()
          and (tv_root / "Lucifer · 2016" / "Specials"
               / "Lucifer · 2016 - S00E01 - Unaired Pilot.mkv").exists(),
          str(undone["reasons"][:3]))
    check("the other created folders are gone, because they were empty",
          not (tv_root / "Yakitate Japan" / "Yakitate!! Japan · 2004 - Season 01").exists()
          and not (tv_root / "Sailor Moon Crystal · 2014").exists())
    lib = sqlite3.connect(str(tmp / "matched_data.db"))
    try:
        keys = {r[0] for r in lib.execute("SELECT pin_key FROM matched_pin")}
        check("and the renamed pin came back too, and the re-keyed ones",
              "r2/Star Wars Ewoks · 1985/Season 2 (1986)" in keys
              and "r2/Sailor Moon/1-) Original" in keys
              and "r2/Haikyuu!! To The Top · 2020" in keys, str(keys))
    finally:
        lib.close()
    con = sqlite3.connect(str(tmp / "local_data.db"))
    try:
        eq("the removed copy's row is present again",
           con.execute("SELECT presence FROM local_file WHERE file_id = 13").fetchone()[0],
           "present")
    finally:
        con.close()
    check("the batch reads as undone",
          all(b.undone for b in tv.batches() if b.batch_id != "old"))
    check("and the read is what it was",
          len(tv.changes()) == len(changes))


def check_hand_decisions() -> None:
    """Pins and dismissals, and the one rule that composes them."""
    print("write.HandDecisions")
    eq("folder key carries the root",
       match_write.folder_pin_key("r2", "Grimm · 2011"), "r2/Grimm · 2011")
    eq("separators folded",
       match_write.folder_pin_key("r2", "A\\B\\"), "r2/A/B")
    eq("ancestors run deepest first",
       match_write._ancestor_folder_keys("r2", "A/B/c.mkv"), ["r2/A/B", "r2/A"])

    hands = match_write.HandDecisions(
        {"folder:r2/Grimm · 2011": "tt1830617", "file:9": "tt9"},
        {"folder:r2/Grimm · 2011/Grimm · 2011 - Extras"})
    # The combination people actually type: pin the series, dismiss its extras.
    # Resolving every pin before looking at any dismissal would answer "pinned"
    # here, and a hundred gag reels would land on the series.
    eq("the nearer decision wins, whichever table it is in",
       hands.decide(1, "r2", "Grimm · 2011/Grimm · 2011 - Extras/gag.mkv"),
       ("dismissed", None))
    eq("the outer pin still applies elsewhere",
       hands.decide(2, "r2", "Grimm · 2011/Season 01/e01.mkv"),
       ("pinned", "tt1830617"))
    eq("a file's own pin outranks its folders",
       hands.decide(9, "r2", "Grimm · 2011/Grimm · 2011 - Extras/x.mkv"),
       ("pinned", "tt9"))
    eq("an undecided file is open",
       hands.decide(3, "r1", "Other/x.mkv"), ("open", None))

    # `decision_keys` is the same walk read the other way — *which decision
    # owns this file* rather than *what governs it* — and the two must not
    # drift.  `HandDecisions` now calls it, so this holds them together.
    eq("the public walk is the one HandDecisions uses",
       match_write.decision_keys(9, "r2", "A/B/c.mkv"),
       hands._keys_for(9, "r2", "A/B/c.mkv"))
    eq("and it names the file before any of its folders",
       match_write.decision_keys(9, "r2", "A/B/c.mkv"),
       ["file:9", "folder:r2/A/B", "folder:r2/A"])


def check_decided_attribution(tmp: Path) -> None:
    """Which decision a file is listed UNDER — §22.10.

    The live library has no nested decisions at all (measured 2026-08-27: 34
    folder pins, none inside another), so the rule that a deeper decision
    takes a file off a shallower one's row has no natural example and is
    checked here or nowhere.  Getting it wrong would print a folder pin as
    governing files that the next Match will hand to something else.
    """
    # `app.match_decisions`, reached absolutely: this module runs as
    # `python -m app.local_data.selftest`, so a relative import would have to
    # climb out of `app.local_data` and there is nothing above it to climb to.
    from app.match_decisions import MatchDecisions

    folder = tmp / "decided"
    folder.mkdir(parents=True, exist_ok=True)
    loc = sqlite3.connect(folder / "local_data.db")
    loc.executescript(schema.LOCAL_SQL)
    loc.execute("INSERT INTO local_root (root_id, root_path, reachability)"
                " VALUES ('r2','K:\\TV','ok')")
    files = [(1, "Grimm/Season 01/e01.mkv"), (2, "Grimm/Season 01/e02.mkv"),
             (3, "Grimm/Extras/gag.mkv"), (4, "Grimm/Extras/bts.mkv"),
             (5, "Other/x.mkv")]
    for file_id, rel in files:
        loc.execute(
            "INSERT INTO local_file (file_id, root_id, rel_path, file_name,"
            " presence, probe_status) VALUES (?,'r2',?,?,'present','ok')",
            (file_id, rel, rel.rsplit("/", 1)[-1]))
    loc.commit()
    loc.close()

    lib = sqlite3.connect(folder / "matched_data.db")
    lib.executescript(schema.MATCHED_SQL)
    lib.execute("INSERT INTO matched_pin (pin_scope, pin_key, tconst,"
                " created_at) VALUES ('folder','r2/Grimm','tt_grimm','x')")
    lib.execute("INSERT INTO matched_dismissal (dismiss_scope, dismiss_key,"
                " created_at) VALUES ('folder','r2/Grimm/Extras','x')")
    lib.execute("INSERT INTO matched_pin (pin_scope, pin_key, tconst,"
                " created_at) VALUES ('file','2','tt_other','x')")
    lib.commit()
    lib.close()

    print("match_decisions.decided_items")
    by_key = {i.item_key: i for i in MatchDecisions(folder).decided_items()}
    eq("three decisions come back", sorted(by_key), ["2", "r2/Grimm",
                                                     "r2/Grimm/Extras"])
    # The series pin reaches four files, but two are spoken for: the extras by
    # the dismissal inside it, and e02 by its own pin.
    eq("a folder pin does not claim files a nearer decision owns",
       sorted(f.file_id for f in by_key["r2/Grimm"].files), [1])
    eq("the inner dismissal takes the extras",
       sorted(f.file_id for f in by_key["r2/Grimm/Extras"].files), [3, 4])
    eq("a file's own pin takes it off its folder's row",
       sorted(f.file_id for f in by_key["2"].files), [2])
    eq("and a file under no decision is on no row",
       sum(len(i.files) for i in by_key.values()), 4)
    # Every file each row claims is a file the MATCHER would hand it — the two
    # walks agreeing on real rows, not just on a key list.
    hands = match_write.HandDecisions(
        {"folder:r2/Grimm": "tt_grimm", "file:2": "tt_other"},
        {"folder:r2/Grimm/Extras"})
    agreed = all(
        hands.decide(f.file_id, "r2", f.rel_path)[0]
        == ("dismissed" if item.decision == "dismissed" else "pinned")
        for item in by_key.values() for f in item.files)
    eq("the window and the matcher agree file by file", agreed, True)

    # **A dismissal over unmatched files is already satisfied**, and that is
    # not a quirk of an empty fixture: "applied" means the library does what
    # the decision says, and a dismissal says *hold nothing for these*.  An
    # empty `matched_title_file` does exactly that.  Only the two pins are
    # owed, because a pin asks for a row that is not there.
    eq("a dismissal nothing contradicts is already satisfied",
       by_key["r2/Grimm/Extras"].decision_applied, True)
    eq("but a pin with no library row behind it is owed",
       [by_key["r2/Grimm"].decision_applied, by_key["2"].decision_applied],
       [False, False])


def _suggest_fixture(tmp: Path) -> tuple[Path, Path]:
    """A catalogue and an index small enough to reason about by hand."""
    tmp.mkdir(parents=True, exist_ok=True)
    online, index = tmp / "online_data.db", tmp / "match_index.db"
    con = sqlite3.connect(online)
    con.executescript(
        "CREATE TABLE media (id TEXT PRIMARY KEY, kind TEXT, title TEXT,"
        " original_title TEXT, year INTEGER, runtime INTEGER, rating REAL,"
        " votes INTEGER);"
        "CREATE TABLE title_crew (tconst TEXT PRIMARY KEY, directors TEXT);"
        "CREATE TABLE name (nconst TEXT PRIMARY KEY, primary_name TEXT);")
    rows = [
        ("tt_coco_pixar", "movie", "Coco", 2017, 105, 723020),
        ("tt_coco_short", "movie", "Coco", 2017, 98, 52),
        ("tt_millennium", "movie", "Millennium Actress", 2001, 87, 37467),
        ("tt_grimm_tv", "tv", "Grimm", 2011, 45, 141969),
        ("tt_grimm_film", "movie", "Grimm", 2013, 5, 0),
        ("tt_peter_pan", "movie", "Peter Pan", 1953, 77, 167201),
        ("tt_unrelated", "movie", "Peter Kay Live", 2000, 70, 900000),
    ]
    for tconst, kind, title, year, runtime, votes in rows:
        con.execute("INSERT INTO media (id, kind, title, original_title, year,"
                    " runtime, rating, votes) VALUES (?,?,?,?,?,?,7.0,?)",
                    (tconst, kind, title, title, year, runtime, votes))
    con.commit()
    con.close()

    idx = sqlite3.connect(index)
    idx.executescript(schema.INDEX_SQL)
    idx.executescript(schema.INDEX_INDEX_SQL)
    for tconst, kind, title, year, runtime, votes in rows:
        idx.execute("INSERT INTO mindex_entry (norm_title, tconst, media_kind,"
                    " year, runtime_min, imdb_votes, match_weight)"
                    " VALUES (?,?,?,?,?,?,1.0)",
                    (match_parse.normalise(title), tconst, kind, year, runtime,
                     votes))
    idx.commit()
    idx.close()
    return index, online


def check_suggest(tmp: Path) -> None:
    """The ten, and the four things about them that are easy to get wrong."""
    print("match.suggest")
    eq("a different title scores nothing",
       round(match_suggest.similarity("abc", ""), 3), 0.0)
    # Characters alone rate these 0.45 and would let the wrong film win; the
    # word half is what puts it below a title that shares an actual word.
    check("the blend punishes a title sharing no word",
          match_suggest.similarity("peter pan ii return to neverland",
                                   "peter kay live at the top of the tower")
          < match_suggest.similarity("peter pan ii return to neverland",
                                     "peter pan"),
          "the character measure is dominating")
    weights = match_suggest.shares([2.0, 1.0, -3.0])
    check("shares sum to one", abs(sum(weights) - 1.0) < 1e-9, str(weights))
    check("shares are ordered", weights[0] > weights[1] > weights[2],
          str(weights))
    eq("no candidates, no shares", match_suggest.shares([]), [])

    index, online = _suggest_fixture(tmp)
    engine = match_suggest.Suggester(index, online)
    try:
        check("a fixture with both files is available", engine.available)

        # 1. The case the whole module exists for: Match refused these two at
        #    0.034 apart, and the popularity prior is what separates them.
        found = engine.for_query("Coco", year=2017, duration_s=101 * 60)
        eq("both Cocos found", [s.tconst for s in found[:2]],
           ["tt_coco_pixar", "tt_coco_short"])
        check("the famous one takes most of the share",
              found[0].share > 0.9 > found[1].share,
              f"{found[0].share:.3f} vs {found[1].share:.3f}")
        check("the two scores Match refused are still close",
              abs(found[0].match_score - found[1].match_score) < 0.10,
              "the fixture no longer reproduces the below_margin case")

        # 2. A typo the exact key cannot reach.  ``found_by`` names the pass,
        #    so a change that finds it some other way is visible rather than
        #    silently as good.
        typo = engine.for_query("Millenium Actress", year=2001)
        eq("the typo is found", typo[0].tconst, "tt_millennium")
        eq("and the stem pass is what found it", typo[0].found_by, "stem")

        # 3. Votes may rank; they may not carry a title that does not match.
        #    ``tt_unrelated`` has 900,000 votes and shares no word.
        # ``tt_unrelated`` has 900,000 votes to Peter Pan's 167,201 and shares
        # one word; five times the prior must not beat the title that matches.
        peter = engine.for_query("Peter Pan II Return to Neverland")
        eq("popularity cannot outrank the title", peter[0].tconst,
           "tt_peter_pan")
        check("and the loud one is still offered",
              "tt_unrelated" in [s.tconst for s in peter],
              "the wrong answer was hidden rather than ranked")

        # 4. A folder is scored without a duration, so an extras folder full of
        #    three-minute clips still ranks its series first.  This is the
        #    check that fails if `for_folder` ever starts passing a median.
        folder = engine.for_folder("Grimm · 2011", kind="tv")
        eq("the folder finds the series", folder[0].tconst, "tt_grimm_tv")
        check("and it beats the same-named film",
              folder[0].share > folder[1].share,
              str([(s.tconst, round(s.share, 3)) for s in folder]))
    finally:
        engine.close()


def check_config(tmp: Path) -> None:
    print("config")
    cfg = config_mod.Config()
    media = tmp / "Media"
    (media / "Movies").mkdir(parents=True, exist_ok=True)

    root = cfg.add_root(media)
    eq("first root id", root.root_id, "r1")

    try:
        cfg.add_root(media / "Movies")
        check("nested root rejected", False, "no error raised")
    except config_mod.ConfigError:
        check("nested root rejected", True)

    try:
        cfg.add_root(media)
        check("duplicate root rejected", False, "no error raised")
    except config_mod.ConfigError:
        check("duplicate root rejected", True)

    other = tmp / "Other"
    other.mkdir(exist_ok=True)
    second = cfg.add_root(other)
    eq("second root id", second.root_id, "r2")

    moved = tmp / "MediaMoved"
    moved.mkdir(exist_ok=True)
    cfg.repoint_root("r1", moved)
    eq("repoint keeps the id", cfg.root_by_id("r1").root_path, str(moved.resolve()))

    path = tmp / "config.json"
    config_mod.save(cfg, path)
    again = config_mod.load(path)
    eq("round-trips roots", len(again.roots), 2)
    eq("round-trips the counter", again.next_root_number, 3)
    eq("round-trips thresholds", again.accept_score, cfg.accept_score)

    (tmp / "broken.json").write_text("{not json", encoding="utf-8")
    broken = config_mod.load(tmp / "broken.json")
    eq("corrupt config does not explode", len(broken.roots), 0)
    check("corrupt config left on disk", (tmp / "broken.json").exists())


def check_sort_title() -> None:
    print("sort_title")
    eq("the stripped", match_write.sort_title_of("The Matrix"), "Matrix")
    eq("a stripped", match_write.sort_title_of("A Fish Called Wanda"),
       "Fish Called Wanda")
    eq("case preserved", match_write.sort_title_of("Alien"), "Alien")
    eq("theatre not stripped", match_write.sort_title_of("Theatre of Blood"),
       "Theatre of Blood")


# =========================================================== pipeline checks

# Runtimes are 1 minute because the fixtures are one-second clips, and the
# runtime signal is real: a 136-minute catalogue entry against a one-second
# file is a 25%+ mismatch, which correctly drives the score below the accept
# bar.  Making the fixtures agree keeps this test about matching rather than
# about ffmpeg encoding time.  The runtime signal itself -- both the bonus and
# the penalty -- is exercised directly in check_scoring().
_TITLES = [
    # tconst, kind, title, original, year, runtime_min, genres, qid
    ("tt0133093", "movie", "The Matrix", "The Matrix", 1999, 1,
     "Action,Sci-Fi", "Q83495"),
    ("tt1375666", "movie", "Inception", "Inception", 2010, 1,
     "Action,Sci-Fi,Thriller", "Q25188"),
    ("tt0903747", "tv", "Breaking Bad", "Breaking Bad", 2008, 1,
     "Crime,Drama,Thriller", "Q1079"),
    ("tt0910970", "movie", "WALL·E", "WALL·E", 2008, 1,
     "Animation,Adventure", "Q104905"),
]


def build_fake_catalogue(path: Path) -> None:
    """A four-title ``online_data.db`` with the tables Match actually reads.

    Deliberately built from the real column names rather than a simplified
    shape: if the catalogue's schema drifts, this should break here rather than
    against the user's eight-gigabyte file.
    """
    conn = sqlite3.connect(str(path))
    conn.executescript("""
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE media (
            id TEXT PRIMARY KEY, kind TEXT, title_type TEXT, title TEXT,
            original_title TEXT, year INTEGER, end_year INTEGER,
            runtime INTEGER, adult INTEGER, genres TEXT, category TEXT,
            country TEXT, language TEXT, rating REAL, votes INTEGER,
            artwork TEXT, overview TEXT, wikipedia TEXT, qid TEXT);
        CREATE TABLE title_genre (tconst TEXT, genre TEXT,
            PRIMARY KEY (tconst, genre));
        CREATE TABLE title_akas (tconst TEXT, ordering INTEGER, title TEXT,
            region TEXT, language TEXT, types TEXT, attributes TEXT,
            is_original_title INTEGER);
        CREATE TABLE title_episode (tconst TEXT PRIMARY KEY,
            parent_tconst TEXT, season_number INTEGER, episode_number INTEGER);
        -- ``title`` is the raw IMDb table (``online_data/schema.py``'s
        -- IMDB_SQL).  This fixture had no ``title`` until 2026-08-25, and that
        -- is exactly why `episode tconst resolved` was RED: since
        -- ``episode_title`` was folded in, ``episode_tconst_lookup`` LEFT JOINs
        -- it, the join raised `no such table`, and the function's own
        -- `except sqlite3.Error: return {}` turned that raise into "no episodes
        -- matched".  **A fixture has to carry every table the query names, or
        -- the swallow is the thing under test.**
        CREATE TABLE title (tconst TEXT PRIMARY KEY, title_type TEXT,
            primary_title TEXT, original_title TEXT, is_adult INTEGER,
            start_year INTEGER, end_year INTEGER, runtime_minutes INTEGER,
            genres TEXT);
        CREATE TABLE wd_item (qid TEXT PRIMARY KEY, tconst TEXT, label TEXT,
            description TEXT, publication_date TEXT, duration_minutes REAL,
            image_url TEXT, wikipedia_url TEXT);
        CREATE TABLE wd_country (qid TEXT, value_qid TEXT, label TEXT,
            PRIMARY KEY (qid, value_qid));
        CREATE TABLE wd_language (qid TEXT, value_qid TEXT, label TEXT,
            PRIMARY KEY (qid, value_qid));
    """)
    conn.execute("INSERT INTO meta (key, value) VALUES ('built_at','2026-08-22T00:00:00Z')")

    for tconst, kind, title, original, year, runtime, genres, qid in _TITLES:
        conn.execute(
            "INSERT INTO media (id, kind, title_type, title, original_title, "
            "year, runtime, adult, genres, votes, rating, qid) "
            "VALUES (?,?,?,?,?,?,?,0,?,?,?,?)",
            (tconst, kind, "movie" if kind == "movie" else "tvSeries",
             title, original, year, runtime, genres, 100000, 8.5, qid))
        for genre in genres.split(","):
            conn.execute("INSERT INTO title_genre (tconst, genre) VALUES (?,?)",
                         (tconst, genre))
        conn.execute("INSERT INTO wd_item (qid, tconst, label) VALUES (?,?,?)",
                     (qid, tconst, title))

    # The Matrix is a US/Australian co-production in two languages -- the case
    # media.country would collapse to one arbitrary value.
    conn.executemany("INSERT INTO wd_country (qid, value_qid, label) VALUES (?,?,?)",
                     [("Q83495", "Q30", "United States"),
                      ("Q83495", "Q408", "Australia"),
                      ("Q25188", "Q30", "United States")])
    conn.executemany("INSERT INTO wd_language (qid, value_qid, label) VALUES (?,?,?)",
                     [("Q83495", "Q1860", "English"),
                      ("Q83495", "Q188", "German"),
                      ("Q25188", "Q1860", "English")])

    conn.executemany(
        "INSERT INTO title_episode (tconst, parent_tconst, season_number, "
        "episode_number) VALUES (?,?,?,?)",
        [("tt1054724", "tt0903747", 2, 5), ("tt1054725", "tt0903747", 2, 6)])
    # The episode NAMES, which is the half `episode_title` exists for.  Real
    # ones, so a check can assert the name and not merely that a string came
    # back — `S2 E7 · NEGRO Y AZUL` is what §9.7's picker is meant to print.
    conn.executemany(
        "INSERT INTO title (tconst, title_type, primary_title) VALUES (?,?,?)",
        [("tt1054724", "tvEpisode", "Breakage"),
         ("tt1054725", "tvEpisode", "Peekaboo")])

    conn.commit()
    conn.close()


def make_video(path: Path, width: int, height: int, seconds: int = 1) -> bool:
    """Generate a real video file, then backdate it.

    The backdating is not incidental.  Scan deliberately skips anything
    modified within ``schema.FRESH_SECONDS`` because a file still being copied
    reports the duration of however much of it has landed -- so a freshly
    written test file is correctly invisible to Scan.  Ageing the fixture is
    the honest way to test the rest of the pipeline; loosening the rule for the
    test's convenience would delete the protection it exists to provide.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    argv = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc=size={width}x{height}:rate=24:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(path),
    ]
    try:
        subprocess.run(argv, check=True, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    if not path.exists():
        return False
    age(path)
    return True


def age(path: Path, hours: int = 2) -> None:
    """Push a file's mtime into the past, so Scan stops treating it as fresh."""
    import os
    import time
    stamp = time.time() - hours * 3600
    os.utime(path, (stamp, stamp))


def _run(stage: str, data_dir: Path, extra: list[str] | None = None) -> int:
    argv = ["--stage", stage, "--data-dir", str(data_dir)] + (extra or [])
    return worker.main(argv)


def _one(db: Path, sql: str, params=()):
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        row = conn.execute(sql, params).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def _file_id(data_dir: Path, rel_path: str):
    return _one(data_dir / "local_data.db",
                "SELECT file_id FROM local_file WHERE rel_path = ?",
                (rel_path,))


def check_pipeline(tmp: Path) -> None:
    print("pipeline")
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        print("  skip  ffmpeg/ffprobe not installed — pipeline checks skipped")
        return

    data_dir = tmp / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    media = tmp / "Library"

    build_fake_catalogue(data_dir / "online_data.db")

    ok = True
    ok &= make_video(media / "Movies" / "The Matrix (1999)" /
                     "The.Matrix.1999.2160p.BluRay.x265-GRP.mkv", 3840, 2160)
    ok &= make_video(media / "Movies" / "Inception (2010)" /
                     "Inception.2010.1080p.BluRay.x264.mkv", 1920, 1080)
    ok &= make_video(media / "TV" / "Breaking Bad" / "Season 2" /
                     "Breaking.Bad.S02E05.720p.HDTV.mkv", 1280, 720)
    # A title whose punctuation only survives normalisation: WALL·E in the
    # catalogue, WALL-E on disk, "wall e" to both after normalise().
    ok &= make_video(media / "Movies" / "WALL-E (2008)" /
                     "WALL-E.2008.1080p.BluRay.mkv", 1920, 1080)
    # Nothing in the catalogue answers to this, so it must be parked.
    ok &= make_video(media / "Movies" / "Unknown Thing (2021)" /
                     "Unknown.Thing.2021.1080p.mkv", 1920, 1080)
    if not ok:
        check("test videos generated", False, "ffmpeg failed")
        return
    check("test videos generated", True)

    cfg = config_mod.Config()
    cfg.add_root(media)
    config_mod.save(cfg, data_dir / "config.json")

    # ---- scan ------------------------------------------------------------
    eq("scan exits ok", _run("scan", data_dir), 0)
    conn = store.open_local(data_dir / "local_data.db")
    eq("scan found five files",
       conn.execute("SELECT count(*) FROM local_file").fetchone()[0], 5)
    eq("all present",
       conn.execute("SELECT count(*) FROM local_file WHERE presence='present'"
                    ).fetchone()[0], 5)
    check("instance id stamped",
          bool(store.get_local_meta(conn, "instance_id")))
    conn.close()

    # ---- probe -----------------------------------------------------------
    eq("probe exits ok", _run("probe", data_dir), 0)
    conn = store.open_local(data_dir / "local_data.db")
    eq("all probed ok",
       conn.execute("SELECT count(*) FROM local_file WHERE probe_status='ok'"
                    ).fetchone()[0], 5)
    row = conn.execute(
        "SELECT width, height, resolution_class, audio_count FROM local_file "
        "WHERE file_name LIKE 'The.Matrix%'").fetchone()
    eq("4k width read", row["width"], 3840)
    eq("4k classified", row["resolution_class"], "4k")
    eq("audio stream counted", row["audio_count"], 1)
    eq("streams recorded",
       conn.execute("SELECT count(*) FROM local_stream").fetchone()[0] >= 8, True)
    eq("raw json kept",
       conn.execute("SELECT count(*) FROM local_probe_raw").fetchone()[0], 5)

    # Re-probing must be a no-op: this is what keeps a rescan cheap.
    eq("nothing left to probe", len(probe.plan(conn)), 0)
    conn.close()

    # ---- match -----------------------------------------------------------
    eq("match exits ok", _run("match", data_dir), 0)
    lib = sqlite3.connect(str(data_dir / "matched_data.db"))
    lib.row_factory = sqlite3.Row

    titles = {r["tconst"]: r for r in lib.execute("SELECT * FROM matched_title")}
    check("Matrix matched", "tt0133093" in titles, str(list(titles)))
    check("Inception matched", "tt1375666" in titles, str(list(titles)))
    check("Breaking Bad matched", "tt0903747" in titles, str(list(titles)))

    if "tt0133093" in titles:
        m = titles["tt0133093"]
        eq("decade stored", m["decade"], 1990)
        eq("sort title stripped", m["sort_title"], "Matrix")
        eq("4k copy flagged", m["has_4k_copy"], 1)
        eq("best resolution", m["best_resolution_class"], "4k")
        eq("copy counted", m["copy_count"], 1)

    countries = [r[0] for r in lib.execute(
        "SELECT country FROM matched_title_country WHERE tconst='tt0133093' "
        "ORDER BY country")]
    eq("both countries kept", countries, ["Australia", "United States"])
    languages = [r[0] for r in lib.execute(
        "SELECT language FROM matched_title_language WHERE tconst='tt0133093' "
        "ORDER BY language")]
    eq("both languages kept", languages, ["English", "German"])

    genres = [r[0] for r in lib.execute(
        "SELECT genre FROM matched_title_genre WHERE tconst='tt0133093' "
        "ORDER BY genre")]
    eq("genres exploded", genres, ["Action", "Sci-Fi"])

    ep = lib.execute(
        "SELECT season_number, episode_number, episode_tconst, file_role "
        "FROM matched_title_file WHERE tconst='tt0903747'").fetchone()
    check("episode placed", ep is not None)
    if ep:
        eq("season recorded", ep["season_number"], 2)
        eq("episode recorded", ep["episode_number"], 5)
        eq("episode tconst resolved", ep["episode_tconst"], "tt1054724")
        eq("episode role", ep["file_role"], "episode")

    parked = lib.execute("SELECT * FROM matched_unresolved_file").fetchall()
    eq("the unknown film was parked, not guessed", len(parked), 1)
    if parked:
        eq("parked title guessed", parked[0]["guess_title"], "Unknown Thing")
        eq("parked reason", parked[0]["reject_reason"], "no_candidate")

    meta = dict(lib.execute("SELECT meta_key, meta_value FROM matched_meta"))
    check("thresholds stamped into the run", "accept_score" in meta, str(meta))
    check("catalogue build recorded", meta.get("catalogue_built_at") ==
          "2026-08-22T00:00:00Z", str(meta.get("catalogue_built_at")))

    # Filter option lists -- the queries §9.4 will actually run.
    decades = [r[0] for r in lib.execute(
        "SELECT DISTINCT decade FROM matched_title WHERE media_kind='movie' "
        "AND decade IS NOT NULL ORDER BY decade")]
    eq("movie decades from the library", decades, [1990, 2000, 2010])
    lib.close()

    first_added = _added_at(data_dir, "tt0133093")

    # ---- rescan after a rename ------------------------------------------
    old = media / "Movies" / "The Matrix (1999)"
    new = media / "Films" / "The Matrix (1999)"
    new.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(old), str(new))

    eq("rescan exits ok", _run("scan", data_dir), 0)
    conn = store.open_local(data_dir / "local_data.db")
    run_row = conn.execute(
        "SELECT files_moved, files_missing FROM local_scan_run "
        "ORDER BY epoch DESC LIMIT 1").fetchone()
    eq("move detected", run_row["files_moved"], 1)
    eq("nothing marked missing by a move", run_row["files_missing"], 0)
    eq("still five files",
       conn.execute("SELECT count(*) FROM local_file").fetchone()[0], 5)
    eq("moved file kept its probe row",
       conn.execute("SELECT count(*) FROM local_file WHERE presence='present' "
                    "AND probe_status='ok'").fetchone()[0], 5)
    eq("nothing to re-probe after a move", len(probe.plan(conn)), 0)
    conn.close()

    # added_at must survive a rebuild, or every title looks new every run.
    eq("re-match exits ok", _run("match", data_dir), 0)
    eq("added_at carried forward", _added_at(data_dir, "tt0133093"), first_added)


    # ---- what a person decided, honoured by the next Match ---------------
    # The one parked file gets pinned to a title it did not score against, and
    # a whole folder gets dismissed.  Both are written the way Window 8 writes
    # them — straight into the live library's user tables — and the assertions
    # below are about the NEXT run reading them.
    live = data_dir / "matched_data.db"
    parked_id = _one(live, "SELECT file_id FROM matched_unresolved_file")
    conn = store.open_local(data_dir / "local_data.db")
    row = conn.execute("SELECT root_id, rel_path FROM local_file "
                       " WHERE file_id = ?", (parked_id,)).fetchone()
    parked_root, parked_rel = row["root_id"], row["rel_path"]
    ep_root, ep_rel = conn.execute(
        "SELECT root_id, rel_path FROM local_file "
        " WHERE rel_path LIKE '%Breaking%'").fetchone()
    conn.close()

    hand = sqlite3.connect(live)
    hand.executescript(schema.MATCHED_USER_SQL)
    hand.execute("INSERT OR REPLACE INTO matched_pin "
                 "(pin_scope, pin_key, tconst, pin_note, created_at) "
                 "VALUES ('file', ?, 'tt1375666', '', ?)",
                 (match_write.file_pin_key(parked_id), store.utc_now()))
    ep_folder = ep_rel.replace("\\", "/").split("/")[0]
    hand.execute("INSERT OR REPLACE INTO matched_dismissal "
                 "(dismiss_scope, dismiss_key, dismiss_note, created_at) "
                 "VALUES ('folder', ?, '', ?)",
                 (match_write.folder_pin_key(ep_root, ep_folder),
                  store.utc_now()))
    hand.commit()
    hand.close()

    eq("match after a decision exits ok", _run("match", data_dir), 0)
    conn = sqlite3.connect(live)
    conn.row_factory = sqlite3.Row
    try:
        eq("the pinned file landed on the pinned title",
           _one(live, "SELECT tconst FROM matched_title_file WHERE file_id = ?",
                (parked_id,)), "tt1375666")
        eq("nothing is parked any more",
           conn.execute("SELECT count(*) FROM matched_unresolved_file"
                        ).fetchone()[0], 0)
        # A dismissed file is neither matched NOR parked: leaving it parked
        # would offer the same decision for ever, which is the whole point of
        # having said no.
        eq("the dismissed folder's file is not placed",
           conn.execute("SELECT count(*) FROM matched_title_file "
                        " WHERE file_id = ?", (_file_id(data_dir, ep_rel),)
                        ).fetchone()[0], 0)
        meta = dict(conn.execute(
            "SELECT meta_key, meta_value FROM matched_meta").fetchall())
        eq("dismissals counted in the run", meta.get("files_dismissed"), "1")
        eq("pins counted in the run", meta.get("files_pinned"), "1")
        eq("both decisions carried forward",
           (conn.execute("SELECT count(*) FROM matched_pin").fetchone()[0],
            conn.execute("SELECT count(*) FROM matched_dismissal"
                         ).fetchone()[0]), (1, 1))
    finally:
        conn.close()

    # ---- a deleted file is marked, not dropped ---------------------------
    (new / "The.Matrix.1999.2160p.BluRay.x265-GRP.mkv").unlink()
    eq("scan after delete exits ok", _run("scan", data_dir), 0)
    conn = store.open_local(data_dir / "local_data.db")
    eq("row kept",
       conn.execute("SELECT count(*) FROM local_file").fetchone()[0], 5)
    eq("marked missing",
       conn.execute("SELECT count(*) FROM local_file WHERE presence='missing'"
                    ).fetchone()[0], 1)
    eq("probe row survived the deletion",
       conn.execute("SELECT probe_status FROM local_file WHERE presence='missing'"
                    ).fetchone()["probe_status"], "ok")
    conn.close()

    # ---- an unreachable root leaves its files alone ----------------------
    cfg = config_mod.load(data_dir / "config.json")
    cfg.roots[0].root_path = str(tmp / "NotPluggedIn")
    config_mod.save(cfg, data_dir / "config.json")

    eq("scan with unreachable root exits ok", _run("scan", data_dir), 0)
    conn = store.open_local(data_dir / "local_data.db")
    eq("present files untouched by an unreachable root",
       conn.execute("SELECT count(*) FROM local_file WHERE presence='present'"
                    ).fetchone()[0], 4)
    eq("root marked unreachable",
       conn.execute("SELECT reachability FROM local_root").fetchone()[0],
       "unreachable")
    conn.close()

    # ---- a root REMOVED from config is retired, and Add revives it -------
    # (2026-09-25).  Before this, a removed root's rows stayed present for
    # ever, and adding the folder back under a fresh id doubled every file.
    cfg = config_mod.load(data_dir / "config.json")
    old_root_id = cfg.roots[0].root_id
    cfg.roots[0].root_path = str(media)
    config_mod.save(cfg, data_dir / "config.json")
    eq("scan with the root plugged back in exits ok", _run("scan", data_dir), 0)
    ids_before = sorted(
        r[0] for r in sqlite3.connect(data_dir / "local_data.db").execute(
            "SELECT file_id FROM local_file WHERE presence = 'present'"))
    eq("(its four files are present again)", len(ids_before), 4)
    cfg.remove_root(old_root_id)
    config_mod.save(cfg, data_dir / "config.json")
    eq("scan with no roots is 'unavailable' (nothing to walk)",
       _run("scan", data_dir), worker.EXIT_UNAVAILABLE)
    other_root = tmp / "other-root"
    other_root.mkdir(exist_ok=True)
    cfg.add_root(other_root)
    config_mod.save(cfg, data_dir / "config.json")
    eq("scan without the removed root exits ok", _run("scan", data_dir), 0)
    conn = store.open_local(data_dir / "local_data.db")
    eq("the removed root's files are marked missing, not deleted",
       (conn.execute("SELECT count(*) FROM local_file WHERE presence='present'"
                     ).fetchone()[0],
        conn.execute("SELECT count(*) FROM local_file").fetchone()[0]), (0, 5))
    eq("and the root itself reads 'removed'",
       conn.execute("SELECT reachability FROM local_root WHERE root_id = ?",
                    (old_root_id,)).fetchone()[0], "removed")
    eq("a second scan has nothing left to retire",
       (_run("scan", data_dir), conn.execute(
           "SELECT files_missing FROM local_scan_run ORDER BY epoch DESC LIMIT 1"
           ).fetchone()[0]), (0, 0))
    conn.close()
    from . import scan as scan_mod
    eq("retired_root_id knows the folder by its old id",
       scan_mod.retired_root_id(data_dir / "local_data.db", media), old_root_id)
    eq("and answers None for a folder it never met",
       scan_mod.retired_root_id(data_dir / "local_data.db", tmp / "nowhere"),
       None)
    eq("and None when there is no database at all",
       scan_mod.retired_root_id(tmp / "no-such.db", media), None)
    cfg.remove_root(cfg.roots[0].root_id)
    revived = cfg.add_root(media, root_id=old_root_id)
    eq("add_root takes the old id back", revived.root_id, old_root_id)
    eq("but never an id already in use",
       config_mod.Config().add_root(media, root_id=None).root_id != ""
       and cfg.add_root(other_root, root_id=old_root_id).root_id != old_root_id,
       True)
    config_mod.save(cfg, data_dir / "config.json")
    eq("scan with the root revived exits ok", _run("scan", data_dir), 0)
    conn = store.open_local(data_dir / "local_data.db")
    eq("the same four rows come back present — no second copy",
       (sorted(r[0] for r in conn.execute(
           "SELECT file_id FROM local_file WHERE presence = 'present'"
           " AND root_id = ?", (old_root_id,))),
        conn.execute("SELECT count(*) FROM local_file").fetchone()[0]),
       (ids_before, 5))
    eq("and the root reads ok again",
       conn.execute("SELECT reachability FROM local_root WHERE root_id = ?",
                    (old_root_id,)).fetchone()[0], "ok")
    eq("(its probe rows never left)",
       conn.execute("SELECT count(*) FROM local_file WHERE root_id = ?"
                    " AND probe_status = 'ok'", (old_root_id,)).fetchone()[0], 5)
    conn.close()
    for extra in [r.root_id for r in cfg.roots if r.root_id != old_root_id]:
        cfg.remove_root(extra)
    config_mod.save(cfg, data_dir / "config.json")

    # ---- preconditions are refused, not crashed --------------------------
    empty = tmp / "empty"
    empty.mkdir(exist_ok=True)
    eq("scan with no roots is 'unavailable'", _run("scan", empty),
       worker.EXIT_UNAVAILABLE)
    eq("match with no catalogue is 'unavailable'", _run("match", empty),
       worker.EXIT_UNAVAILABLE)


def _added_at(data_dir: Path, tconst: str) -> str | None:
    conn = sqlite3.connect(str(data_dir / "matched_data.db"))
    try:
        row = conn.execute(
            "SELECT added_at FROM matched_title WHERE tconst = ?",
            (tconst,)).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


# ===================================================================== main

def check_folder_pass() -> None:
    """The folder-level pass — §11.4.13.  Every rule that reads a folder.

    These are the only checks in this file that are about a SET of files
    rather than one, which is the whole reason the module exists.
    """
    print("folder_pass — numbering consensus")

    # A folder of files that differ only by a number IS an episode run.  This
    # is the Dragon Ball Z shape: no S01E01, no 1x01, no dash for the absolute
    # form, just a bare 001 in the middle of a release name.
    dbz = ["Dragon.Ball.Z.%03d.480p.DBox.DVD.x264-SoM.mkv" % i
           for i in range(1, 40)]
    found = match_folder_pass.numbered_folder(dbz)
    eq("a numbered run is recognised", len(found), 39)
    eq("and the numbers are the episodes",
       found["Dragon.Ball.Z.007.480p.DBox.DVD.x264-SoM.mkv"], 7)

    # Films with numbers in their titles are the reason this rule is about the
    # set and not about one name.  Four films, four numbers, no run.
    check("films with numbers are not a run",
          not match_folder_pass.numbered_folder(
              ["Apollo 13.mkv", "Furious 7.mkv", "District 9.mkv",
               "Blade Runner 2049.mkv"]))

    # Below MIN_RUN nothing is evidence, however tidy it looks.
    check("three numbered files are not enough",
          not match_folder_pass.numbered_folder(
              ["Show 1.mkv", "Show 2.mkv", "Show 3.mkv"]))

    # Numbers that repeat are not a run: two files claiming episode 4 mean the
    # position being read is not an episode number.
    check("repeated numbers are refused",
          not match_folder_pass.numbered_folder(
              ["Show - 1.mkv", "Show - 2.mkv", "Show - 2.mkv ", "Show - 4.mkv",
               "Show - 4.mkv "]))

    # A run may be sparse -- a real collection is missing episodes -- but not
    # arbitrary.  Years scattered across a century are not episodes.
    check("a scattered set is refused",
          not match_folder_pass.numbered_folder(
              ["Doc 1922.mkv", "Doc 1955.mkv", "Doc 1988.mkv",
               "Doc 2011.mkv", "Doc 2024.mkv"]))

    # One opening clip beside forty episodes must not disqualify the folder.
    ok = ["[drgn] Sailor Moon R - %02d.mkv" % i for i in range(1, 40)]
    check("a stray clip does not spoil the run",
          len(match_folder_pass.numbered_folder(ok + ["OP & END.mkv"])) == 39)

    # The title in front of the number, with the release noise cut off it.
    eq("title from a dotted prefix",
       match_folder_pass._title_from_prefix("Dragon.Ball.Z."), "Dragon Ball Z")
    # The `e` alternative must not eat the last letter of *One Piece*.
    eq("title keeps its final e",
       match_folder_pass._title_from_prefix("[Anime Time] One Piece - 0"),
       "One Piece")
    eq("an episode letter is dropped",
       match_folder_pass._title_from_prefix("Yakitate!! Japan.E"),
       "Yakitate!! Japan")
    eq("an Ep. label is dropped",
       match_folder_pass._title_from_prefix("Cowboy Bebop - Ep. "),
       "Cowboy Bebop")

    # A root's top level is never read as a numbered folder, whatever it holds.
    flat = [(i, "r1", "Film %d · 2001.mkv" % i) for i in range(1, 30)]
    readings = {i: [match_parse.Guess(title="Film %d" % i, year=2001)]
                for i in range(1, 30)}
    eq("a root's top level is never numbered",
       match_folder_pass.number_episodes(flat, readings), 0)

    # In a folder, the same set gains a reading -- and the primary is untouched.
    nested = [(i, "r4", "Some Show/Some Show - %02d.mkv" % i)
              for i in range(1, 30)]
    readings = {i: [match_parse.Guess(title="Some Show", kind=None,
                                      norm_title="some show")]
                for i in range(1, 30)}
    gained = match_folder_pass.number_episodes(nested, readings)
    check("a numbered folder gains readings", gained == 29)
    check("reading 1 is never edited",
          readings[5][0].episode is None and readings[5][0].kind is None)
    added = [g for g in readings[5] if g.reading_no in (5, 6)]
    check("the added reading carries the number",
          bool(added) and added[0].episode == 5 and added[0].kind == "tv")
    # What the run says beyond the number: its size vouches for the prefix
    # title (reading 5 only) and its extent bounds the series from below
    # (both readings).  Reading 1 gets neither.
    by_no = {g.reading_no: g for g in readings[5]}
    check("reading 5 carries the run's size and extent",
          by_no[5].run_size == 29 and by_no[5].run_extent == 29,
          f"size={by_no[5].run_size} extent={by_no[5].run_extent}")
    check("reading 1 carries neither",
          by_no[1].run_size is None and by_no[1].run_extent is None)

    # A file whose name parses as television already has reading 4 -- the
    # top-level folder -- under the same (title, year, kind) key the run's
    # reading would take.  The run's reading must still be appended: it is
    # the one carrying the number and the extent.
    crowded = [(i, "r4", "One Piece/Episode 001-206/[AT] One Piece - %04d - %d"
                "' Survival Rate.mkv" % (i, i)) for i in range(1, 31)]
    readings = {i: match_parse.readings(p) for i, _r, p in crowded}
    check("the fixture has reading 4 in the way",
          any(g.reading_no == 4 and g.norm_title == "one piece"
              for g in readings[16]))
    match_folder_pass.number_episodes(crowded, readings)
    five = [g for g in readings[16] if g.reading_no == 5]
    check("the run's reading is appended beside reading 4",
          bool(five) and five[0].episode == 16 and five[0].run_extent == 30,
          f"{[(g.reading_no, g.episode) for g in readings[16]]}")

    # A run that does not start at 1 is the SERIES' absolute numbering -- My
    # Hero Academia's folders run 14-38, 39-63 -- and only place_seasons, which
    # can see the catalogue's boundaries, may turn that into a season.
    mha = [(i, "r4", "MHA/[Anime Time] My Hero Academia - %d.mkv" % i)
           for i in range(89, 114)]
    readings = {i: [match_parse.Guess(title="My Hero Academia",
                                      norm_title="my hero academia")]
                for i in range(89, 114)}
    match_folder_pass.number_episodes(mha, readings)
    added = [g for g in readings[95] if g.reading_no in (5, 6)]
    check("a run starting high is absolute, not an episode",
          bool(added) and added[0].episode is None
          and added[0].absolute_episode == 95)

    print("folder_pass — a bare number becomes an episode when the run says so")
    # `[drgn] Sailor Moon R - 05` beside `[drgn] Sailor Moon R Movie`: the
    # shared prefix stops at the R and the number follows a separator.
    smr = ["[drgn] Sailor Moon R - %02d.mkv" % i for i in range(1, 44)]
    smr += ["[drgn] Sailor Moon R Movie.mkv", "[drgn] Sailor Moon R Make Up.mkv",
            "OP & END.mkv"]
    found = match_folder_pass.numbered_folder(smr)
    eq("a run behind a separator is still a run", len(found), 43)
    # `Supers - 01` beside `SuperS Special`: the prefix is case-folded.
    sms = ["[drgn] Sailor Moon Supers - %02d.mkv" % i for i in range(1, 40)]
    sms += ["[drgn] Sailor Moon SuperS Special.mkv",
            "[drgn] Sailor Moon Supers Movie.mkv", "OP & END.mkv"]
    eq("a prefix that differs only in case still numbers the run",
       len(match_folder_pass.numbered_folder(sms)), 39)
    check("and the strays are not numbered",
          "[drgn] Sailor Moon R Movie.mkv" not in found)
    # The parser calls the 5 absolute; the run, which starts at 1, calls it
    # episode 5, and the placed reading borrows that.  My Hero Academia's
    # `Season 02/` run starts at 14, so its 14 stays a bare number.
    smr_files = [(i, "r4", "Sailor Moon/1-) Original/s2-) Sailor Moon R/" + n)
                 for i, n in enumerate(smr, 1)]
    smr_readings = {i: match_parse.readings(p) for i, _r, p in smr_files}
    match_folder_pass.number_episodes(smr_files, smr_readings)
    won = next(g for g in smr_readings[5] if g.reading_no == 4)
    check("the folder reading has the season and a bare number",
          won.season == 2 and won.episode is None and won.absolute_episode == 5,
          f"{won}")
    placed = worker.numbered_by_run(won, smr_readings[5])
    eq("borrowed from the run that starts at 1", placed.episode, 5)
    mha_files = [(i, "r4", "MHA/Season 02/[Anime Time] My Hero Academia - %d.mkv" % i)
                 for i in range(14, 39)]
    mha_readings = {i: match_parse.readings(p) for i, _r, p in mha_files}
    match_folder_pass.number_episodes(mha_files, mha_readings)
    prim = mha_readings[14][0]
    check("a run that starts high leaves the bare number alone",
          worker.numbered_by_run(prim, mha_readings[14]).episode is None,
          f"{prim}")

    # A folder whose files claim SEVERAL seasons is several answers, not a
    # missing one: `Lucifer/Featurettes/` must not become season 3 because
    # 3 was the only season with room for twenty files.
    feat = {"tt_luc": [{"file_id": i, "season_number": s, "episode_number": None}
                       for i, s in enumerate((1, 1, 2, 2, 3, 5, 5), 1)]}
    where = {i: ("r2", "Lucifer/Featurettes", None) for i in range(1, 8)}
    luc = {1: (13, 2016, 2016), 2: (18, 2016, 2017), 3: (26, 2017, 2018),
           4: (10, 2019, 2019), 5: (16, 2020, 2021)}
    match_folder_pass.place_seasons(feat, where, {"tt_luc": luc}.get)
    eq("a folder claiming several seasons keeps them",
       [r["season_number"] for r in feat["tt_luc"]], [1, 1, 2, 2, 3, 5, 5])
    # Smallville: `Featurettes/Season 8/` claims 8 beside the real `Season 8/`,
    # and both folders carry the series' own 2001.  The collision goes through
    # the ladder, but 2001 is the series' first year and says nothing, so the
    # ladder settles nothing and both keep 8 -- instead of both becoming 1.
    sv = {"tt_sv": ([{"file_id": i, "season_number": 8, "episode_number": i,
                      "file_role": "episode"} for i in range(1, 23)]
                    + [{"file_id": 100 + i, "season_number": 8,
                        "episode_number": None, "file_role": "extra"}
                       for i in range(1, 6)])}
    where = {i: ("r2", "Smallville · 2001/Season 8", 2001) for i in range(1, 23)}
    where.update({100 + i: ("r2", "Smallville · 2001/Featurettes/Season 8", 2001)
                  for i in range(1, 6)})
    seasons = {n: (22, 2000 + n, 2000 + n) for n in range(1, 11)}
    match_folder_pass.place_seasons(sv, where, {"tt_sv": seasons}.get)
    check("the series' own year is not an air year",
          all(r["season_number"] == 8 for r in sv["tt_sv"]),
          f"{sorted({r['season_number'] for r in sv['tt_sv']})}")
    # The run's number beats a bare number read off the title.
    op = match_parse.Guess(title="One Piece", norm_title="one piece", kind="tv",
                           absolute_episode=10, role="episode", reading_no=4)
    run = match_parse.Guess(title="One Piece", norm_title="one piece", kind="tv",
                            episode=160, role="episode", reading_no=5,
                            run_size=206, run_extent=206)
    eq("the run's number wins over a bare number off the title",
       worker.numbered_by_run(op, [op, run]).episode, 160)

    print("folder_pass — season placement")

    # Haikyuu!!: four seasons, and only one of them aired in 2020.
    haikyuu = {1: (25, 2014, 2014), 2: (25, 2015, 2016),
               3: (10, 2016, 2016), 4: (25, 2020, 2020)}
    eq("one season contains the folder's year",
       match_folder_pass.seasons_containing_year(haikyuu, 2020), [4])
    eq("a year in two seasons returns both",
       match_folder_pass.seasons_containing_year(haikyuu, 2016), [2, 3])
    eq("no year is no answer",
       match_folder_pass.seasons_containing_year(haikyuu, None), [])

    # The count filter is ONE-DIRECTIONAL, and that is Ian's rule: a season
    # too small to hold the folder is out, a season larger than the folder just
    # means the collection is incomplete.
    eq("a season smaller than the folder is out",
       match_folder_pass.seasons_big_enough(haikyuu, 25), {1, 2, 4})
    eq("a bigger season is never held against the folder",
       match_folder_pass.seasons_big_enough(haikyuu, 8), {1, 2, 3, 4})

    seasons_for = {"tt_haikyuu": haikyuu}.get

    # The whole point: a sub-series folder whose files say S01E01, colliding
    # with the real season 1, is moved to the season the air year names.
    placements = {"tt_haikyuu": []}
    folders = {}
    for i in range(1, 26):
        placements["tt_haikyuu"].append(
            {"file_id": i, "season_number": 1, "episode_number": i})
        folders[i] = ("r4", "Haikyuu!! · 2014/Season 01", 2014)
    for i in range(101, 126):
        placements["tt_haikyuu"].append(
            {"file_id": i, "season_number": 1, "episode_number": i - 100})
        folders[i] = ("r4", "Haikyuu!! To The Top · 2020/Season 01", 2020)
    moved = match_folder_pass.place_seasons(placements, folders, seasons_for)
    by_id = {r["file_id"]: r for r in placements["tt_haikyuu"]}
    eq("the 2020 folder becomes season 4", by_id[105]["season_number"], 4)
    eq("the 2014 folder stays season 1", by_id[5]["season_number"], 1)
    eq("only the sub-series moved", moved, 25)
    eq("episode numbers are never touched", by_id[105]["episode_number"], 5)

    # No collision, no derivation.  A folder whose season nobody disputes is
    # left exactly as Match left it, even when the air year disagrees.
    quiet = {"tt_haikyuu": [{"file_id": 1, "season_number": 3,
                             "episode_number": 1}]}
    eq("an uncontested season is left alone",
       match_folder_pass.place_seasons(
           quiet, {1: ("r4", "Haikyuu!! · 2014/Season 03", 2014)}, seasons_for),
       0)

    # A pin outranks every derivation, and the ladder is not even consulted.
    pinned = {"tt_haikyuu": [{"file_id": 1, "season_number": 1,
                              "episode_number": 7}]}
    match_folder_pass.place_seasons(
        pinned, {1: ("r4", "Anything/Whatever", 2014)}, seasons_for,
        pinned_seasons={"r4/Anything/Whatever": 4})
    eq("a pinned season wins", pinned["tt_haikyuu"][0]["season_number"], 4)
    eq("and the episode is still the filename's",
       pinned["tt_haikyuu"][0]["episode_number"], 7)

    # A series the catalogue knows no seasons for gets no opinion at all.
    unknown = {"tt_x": [{"file_id": 1, "season_number": 1, "episode_number": 1},
                        {"file_id": 2, "season_number": 1, "episode_number": 1}]}
    eq("no season data is no opinion",
       match_folder_pass.place_seasons(
           unknown, {1: ("r2", "A", 2001), 2: ("r2", "B", 2002)},
           {}.get), 0)


def check_episode_shape() -> None:
    """`resolve` may eliminate a rival on season shape, but never park a file."""
    print("resolve — episode shape and the year range")

    gifted = match_parse.Guess(title="The Gifted", norm_title="the gifted",
                               year=2017, kind="tv", season=2, episode=16,
                               role="episode")
    # Two real series, identical on every signal the scorer has; the 0.0108
    # that separated them was IMDb's vote count and nothing else.
    rows = [_Row(tconst="tt4396630", media_kind="tv", year=2017, end_year=2019,
                 imdb_votes=41055, match_weight=1.0),
            _Row(tconst="tt9136312", media_kind="tv", year=2017, end_year=2018,
                 imdb_votes=2039, match_weight=1.0)]
    seasons = {"tt4396630": {1: (12, 2017, 2018), 2: (17, 2018, 2019)},
               "tt9136312": {1: (13, 2017, 2018)}}
    blind = match_resolve.decide(gifted, rows, None, 0.72, 0.10)
    eq("without the shape check it is a coin toss", blind.reason, "below_margin")
    seeing = match_resolve.decide(gifted, rows, None, 0.72, 0.10,
                                  seasons_for=seasons.get)
    eq("the series with no season 2 is eliminated", seeing.tconst, "tt4396630")

    # It may ELIMINATE, never REFUSE.  Ian's One Piece files say season 20 and
    # IMDb files One Piece as one season of 1,175; no candidate qualifies, so
    # the rule stands down rather than unmatching 1,508 files.
    #
    # **With the two films that share the name, as the live index has it.**
    # The first version of this check had the series alone, and passed while
    # 1,172 files parked: a film cannot fail a question about seasons, so the
    # films "qualified", the stand-down never fired, and the series was
    # eliminated in favour of films that then scored 0.17.
    op = match_parse.Guess(title="One Piece", norm_title="one piece", year=1999,
                           kind="tv", season=20, episode=1043, role="episode")
    op_rows = [_Row(tconst="tt0388629", media_kind="tv", year=1999,
                    end_year=None, runtime_min=24, imdb_votes=180000,
                    match_weight=1.0),
               _Row(tconst="tt0215010", media_kind="movie", year=1999,
                    runtime_min=75, imdb_votes=546, match_weight=1.0),
               _Row(tconst="tt10109772", media_kind="movie", year=2018,
                    runtime_min=8, imdb_votes=6, match_weight=1.0)]
    op_seasons = {"tt0388629": {1: (1175, 1999, 2026)}}
    verdict = match_resolve.decide(op, op_rows, 24 * 60, 0.72, 0.10,
                                   seasons_for=op_seasons.get)
    eq("no qualifying SERIES means no change, films or not",
       verdict.tconst, "tt0388629")
    check("can_hold says no opinion when it has none",
          match_resolve.can_hold({}, op))

    # A rival that happens to have the household's season number is still
    # out when neither its season nor its whole run can hold the episode:
    # the 2023 live-action lists a season 3 of one episode, 17 in all, and
    # `S03E78` is the seventy-eighth episode of something much longer.
    op3 = match_parse.Guess(title="One Piece", norm_title="one piece",
                            kind="tv", season=3, episode=78, role="episode")
    live = _Row(tconst="tt11737520", media_kind="tv", year=2023,
                runtime_min=60, imdb_votes=210000, match_weight=1.0)
    both = {"tt0388629": {1: (1175, 1999, 2026)},
            "tt11737520": {1: (8, 2023, 2023), 2: (8, 2026, 2026),
                           3: (1, 2027, 2027)}}
    check("a season too small for the episode does not hold it",
          not match_resolve.can_hold(both["tt11737520"], op3))
    verdict = match_resolve.decide(op3, [op_rows[0], live], 24 * 60,
                                   0.72, 0.10, seasons_for=both.get)
    eq("so nobody holds S03E78, the rule stands down, runtime decides",
       verdict.tconst, "tt0388629")

    # The count question, asked of the whole series.  IMDb's two *Dragon
    # Ball Z* rows score identically on every signal; one has 291 episodes
    # and the other 277, and the folder is numbered to 291.
    dbz = match_parse.Guess(title="Dragon Ball Z", norm_title="dragon ball z",
                            kind="tv", episode=1, role="episode",
                            reading_no=5, run_size=291, run_extent=291)
    dbz_rows = [_Row(tconst="tt0214341", media_kind="tv", year=1996,
                     end_year=2003, runtime_min=24, imdb_votes=179788,
                     match_weight=1.0),
                _Row(tconst="tt0121220", media_kind="tv", year=1989,
                     end_year=1996, runtime_min=24, imdb_votes=104804,
                     match_weight=1.0)]
    dbz_seasons = {"tt0214341": {n: (17, 1996, 2003) for n in range(1, 17)},
                   "tt0121220": {1: (291, 1989, 1996)}}
    blind = match_resolve.decide(dbz, dbz_rows, 25 * 60, 0.72, 0.10)
    eq("without the count it is a tie", blind.reason, "below_margin")
    seeing = match_resolve.decide(dbz, dbz_rows, 25 * 60, 0.72, 0.10,
                                  seasons_for=dbz_seasons.get)
    eq("the run's extent eliminates the shorter series",
       seeing.tconst, "tt0121220")
    # The count is never a ceiling on the SEASON alone: Pokémon's twenty-
    # fourth folder holds episode 1158 and IMDb's season 24 holds 42.
    poke = match_parse.Guess(title="Pokémon", norm_title="pokemon", kind="tv",
                             season=24, episode=1158, role="episode")
    check("an absolute number inside a fan season still holds",
          match_resolve.can_hold({n: (42, 1997 + n, 1997 + n)
                                  for n in range(1, 30)}, poke))
    # Season 0 is the household's specials bucket and claims nothing about
    # size: `S00E06` in a *Thus Spoke Kishibe Rohan* folder moved two placed
    # files onto JoJo before this guard existed.
    sp = match_parse.Guess(title="Thus Spoke Kishibe Rohan",
                           norm_title="thus spoke kishibe rohan", kind="tv",
                           season=0, episode=6, role="episode")
    check("season 0 asks nothing of the count",
          match_resolve.can_hold({1: (4, 2017, 2018)}, sp))

    # The year range.  IMDb files sub-series as seasons of a parent, so the
    # folder's year is a year the series was ON THE AIR, not an error.
    eq("a year inside a series' run is exact",
       match_resolve._year_delta(2018, 2012, 2020, "tv"), 0)
    eq("a year outside it still counts",
       match_resolve._year_delta(2022, 2012, 2020, "tv"), 10)
    eq("films are not given a range",
       match_resolve._year_delta(2018, 2012, 2020, "movie"), 6)
    eq("a missing end year changes nothing",
       match_resolve._year_delta(2018, 2012, None, "tv"), 6)

    # Alicization end to end: an aka of Sword Art Online, six years past the
    # parent's first year, which used to land near 0.19 against a 0.72 bar.
    alic = match_parse.Guess(title="Sword Art Online - Alicization",
                             norm_title="sword art online alicization",
                             year=2018, kind="tv", season=1, episode=1,
                             role="episode")
    sao = [_Row(tconst="tt2250192", media_kind="tv", year=2012, end_year=2020,
                imdb_votes=460000, match_weight=0.7)]
    got = match_resolve.decide(alic, sao, None, 0.72, 0.10)
    eq("an aka inside the run now clears the bar", got.tconst, "tt2250192")


def check_tier2_carries_end_year(tmp: Path) -> None:
    """An aka row must carry the series' end year, or the year range is dead.

    `build_tier2` selected everything but ``end_year`` and inserted into
    every column but ``end_year``, so *Haikyuu!!: To the Top* -- an aka of a
    series stamped 2014-2020 -- took P_YEAR_WRONG against 2014 for its 2020
    folder.  The scoring checks above hand `decide` rows with the column
    filled in and cannot see that the index never fills it; this one builds
    the index from the fixture catalogue and reads the row back.
    """
    print("index — tier 2 carries end_year")
    tmp.mkdir(parents=True, exist_ok=True)
    catalogue = tmp / "online_data.db"
    build_fake_catalogue(catalogue)
    conn = sqlite3.connect(str(catalogue))
    conn.execute("UPDATE media SET end_year = 2013 WHERE id = 'tt0903747'")
    conn.execute(
        "INSERT INTO title_akas (tconst, ordering, title, region, language, "
        "types, attributes, is_original_title) "
        "VALUES ('tt0903747', 9, 'Breaking Bad: Felina', 'US', NULL, "
        "NULL, NULL, 0)")
    conn.commit()
    conn.close()
    index = tmp / "match_index.db"
    stamp = match_index.catalogue_built_at(catalogue)
    match_index.build_tier1(index, catalogue, stamp)
    match_index.build_tier2(index, catalogue, stamp)
    lookup = match_index.Lookup(index)
    try:
        rows = lookup.candidates(match_parse.normalise("Breaking Bad: Felina"))
    finally:
        lookup.close()
    check("the aka is in the index", len(rows) == 1
          and float(rows[0]["match_weight"]) < 0.9, f"{len(rows)} rows")
    eq("and it carries the end year", rows[0]["end_year"] if rows else None,
       2013)


def check_tier2_is_reachable() -> None:
    """`build_tier2` must be CALLED, not merely defined.

    It existed from the start and nothing ever invoked it, so `mindex_entry`
    held no alternate titles at all and every aka-only name -- *Sword Art
    Online: Alicization*, *Haikyuu!!: To the Top* -- was `no_candidate` before
    it was ever scored.  The scoring checks above passed the whole time,
    because they feed candidate rows straight in and never touch the index.

    A check about a *call site* rather than about behaviour, which is unusual
    and is the point: the defect was a missing call, and only a check that
    looks for the call can see it.
    """
    print("worker — the second index tier is reachable")
    import inspect

    source = inspect.getsource(worker.Run.stage_match)
    check("stage_match builds tier 2", "build_tier2" in source)
    check("and only when something parked",
          "if parked and not match_index.is_current" in source)
    check("and it retries what parked", "_retry_parked" in source)
    retry = inspect.getsource(worker.Run._retry_parked)
    check("the retry takes rescued files OUT of the parked list",
          "parked.remove(record)" in retry)
    # And the season ladder runs AFTER the retry: a folder an aka rescued
    # must meet it too, or *Haikyuu!! To The Top* lands on season 1 with its
    # 2020 air year unread -- which is what the run of 2026-09-04 00:04 did.
    check("season placement runs after the tier-2 retry",
          source.index("place_seasons(") > source.index("_retry_parked("))


def check_second_look() -> None:
    """`match.second_look`: a looser question, and the evidence it demands."""
    print("match.second_look")
    from .match import second_look

    class Titles:
        """An index of a few titles: ``(name, tconst, kind, year, end, min, votes)``."""
        def __init__(self, rows, seasons=None):
            self.rows = {}
            for name, tconst, kind, year, end, minutes, votes in rows:
                self.rows.setdefault(match_parse.normalise(name), []).append(
                    _Row(tconst=tconst, media_kind=kind, year=year,
                         end_year=end, runtime_min=minutes, imdb_votes=votes))
            self._seasons = seasons or {}

        def titles_named(self, norm):
            return self.rows.get(norm, [])

        def seasons(self, tconst):
            return self._seasons.get(tconst, {})

    def movie(name, tconst, year, minutes, votes=10000):
        return (name, tconst, "movie", year, None, minutes, votes)

    films = Titles([
        movie("Alien", "tt_alien", 1979, 117),
        movie("Alien: Covenant", "tt_covenant", 2017, 122),
        movie("Covenant", "tt_other", 2017, 90),
        movie("Furious 7", "tt_f7", 2015, 137),
        movie("Aliens", "tt_aliens", 1986, 137),
        movie("Elektra", "tt_elektra", 2005, 97, 100000),
        movie("Elektra", "tt_elektra_obscure", 2005, 102, None),
        movie("Twins", "tt_twin_a", 2000, 90), movie("Twins", "tt_twin_b", 2000, 91),
        movie("The Castle of Cagliostro", "tt_castle", 1979, 100),
        movie("2012", "tt_2012", 2012, 90),
    ])

    def film(name, minutes):
        return second_look.film(name, minutes * 60, films.titles_named)

    eq("an order number, a genre and a dash do not hide the title",
       film("06 Alien - Covenant - Horror 2017 Eng 1080p [H264]", 122),
       "tt_covenant")
    eq("a number on the junk list is still part of a title",
       film("Furious 7 2015 1080p BluRay AAC 2.0x2", 137), "tt_f7")
    eq("the wrong length is refused", film("01 Aliens 1986", 100), None)
    eq("a longer cut may run over when the name says so",
       film("02 Aliens (1986) Special Edition", 154), "tt_aliens")
    eq("and not when it does not", film("02 Aliens (1986)", 154), None)
    eq("a piece of a longer title is refused",
       film("Alien - Covenant 2017", 90), None)
    eq("an obscure namesake is not taken when the famous one misfits",
       film("x Elektra 2005", 102), None)
    eq("two titles that fit equally are neither", film("Twins 2000", 90), None)
    eq("no year: three words and the length",
       film("Lupin - The Castle of Cagliostro [1080p]", 101), "tt_castle")
    eq("no year: a short name is refused", film("Furious 7", 137), None)
    eq("a name that is only a year is not a title", film("2012", 90), None)
    eq("no length, no answer",
       second_look.film("Aliens 1986", None, films.titles_named), None)

    shows = Titles([
        ("Lupin III", "tt_1971", "tv", 1971, 1972, 25, 5000),
        ("Lupin III Part 6", "tt_part6", "tv", 2021, 2022, 25, 900),
        ("Lupin III Part IV", "tt_part4", "tv", 2015, 2015, 25, 900),
        ("Lupin Zero", "tt_zero", "tv", 2022, 2023, 25, 400),
        ("Pokemon", "tt_pokemon", "tv", 1997, 2023, 25, 50000),
        ("Pokemon Chronicles", "tt_chron", "tv", 2006, 2006, 25, 900),
    ], {"tt_1971": {1: (23, 1971, 1972)}, "tt_part6": {6: (24, 2021, 2022)},
        "tt_part4": {1: (14, 2015, 2015), 2: (12, 2015, 2015)},
        "tt_zero": {1: (6, 2022, 2023)},
        "tt_pokemon": {1: (200, 1997, 2002)}, "tt_chron": {1: (22, 2006, 2006)}})

    def series(name, highest):
        return second_look.series(name, highest, shows.titles_named, shows.seasons)

    eq("S06 is Part 6 when the catalogue calls it that",
       series("[LostYears] Lupin III S06 (WEB 1080p) [Dual-Audio]", 24),
       ("tt_part6", 6))
    eq("an episode range in the folder name is not a title",
       series("[SubsPlease] Lupin Zero (01-06) (1080p) [Batch]", 6),
       ("tt_zero", None))
    eq("a series too short for the folder is refused",
       series("Lupin Zero", 12), None)
    eq("part of a longer series name is refused",
       series("Pokemon Chronicles 1998", 20), None)

    # ---- the pass itself ---------------------------------------------------
    folder = "(2015) Lupin III Part IV Italian Adventure [Dual Audio]-Pixel"
    paths = {i: "%s/%02d - Something [1080p].mkv" % (folder, i)
             for i in range(1, 27)}
    paths[50] = "06 Alien - Covenant - Horror 2017 Eng.mkv"
    paths[51] = "Show S01E02 Alien - Covenant 2017.mkv"
    paths[52] = "Alien (1979)/Extras/Alien - Covenant 2017.mkv"
    files = {i: {"root_id": "r1", "rel_path": p, "duration_s": 122 * 60}
             for i, p in paths.items()}
    guesses = {i: match_parse.readings(p) for i, p in paths.items()}
    match_folder_pass.number_episodes(
        [(i, "r1", p) for i, p in paths.items()], guesses)
    both = Titles([])
    both.rows = {**films.rows, **shows.rows}
    both._seasons = shows._seasons
    found = second_look.look(list(paths), files, guesses, both)
    eq("a folder of episodes goes to its series",
       {found[i][0] for i in range(1, 27) if i in found}, {"tt_part4"})
    check("a run longer than any season is left for the catalogue to split",
          26 in found and found[26][1].episode is None
          and found[26][1].absolute_episode == 26, str(found.get(26)))
    check("a loose film is placed as a film",
          50 in found and found[50][0] == "tt_covenant"
          and found[50][1].role == "main" and found[50][1].kind is None)
    check("an S01E02 is never offered to the films", 51 not in found)
    check("and neither is an extra", 52 not in found)
    eq("only parked files are looked at",
       list(second_look.look([50], files, guesses, both)), [50])

    import inspect
    source = inspect.getsource(worker.Run.stage_match)
    check("it runs after the tier-2 retry and before the seasons",
          source.index("_retry_parked(") < source.index("_second_look(")
          < source.index("place_seasons("))


def main() -> int:
    print("app.local_data selftest")
    print("=" * 60)
    tmp = Path(tempfile.mkdtemp(prefix="cinema-selftest-"))
    try:
        check_normalise()
        check_parse()
        check_readings()
        check_resolution()
        check_scoring()
        check_reading_chain()
        check_folder_pass()
        check_episode_shape()
        check_tier2_carries_end_year(tmp / "tier2")
        check_tier2_is_reachable()
        check_second_look()
        check_sort_title()
        check_filenames()
        check_tv_filenames()
        check_tidy_tv(tmp / "tv")
        check_hand_decisions()
        check_decided_attribution(tmp / "decided")
        check_suggest(tmp / "suggest")
        check_config(tmp / "cfg")
        check_pipeline(tmp / "pipe")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("=" * 60)
    if _FAILURES:
        print(f"{len(_FAILURES)} of {_CHECKS} checks FAILED:")
        for name in _FAILURES:
            print(f"  - {name}")
        return 1
    print(f"all {_CHECKS} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
