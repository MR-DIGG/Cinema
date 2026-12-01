"""Scoring a guess against catalogue candidates, and refusing to guess.

**Two bars, and a candidate must clear both.**

    score  >= accept_score    (default 0.72)
    best - second >= margin   (default 0.10)

**The margin test matters as much as the score, and it is the one that gets
deleted first.**  Two candidates scoring 0.80 and 0.79 mean the filename does
not distinguish them; a high score does not make picking one of them safer.
A confidently wrong match is a film that is silently the wrong film, in a
library nobody re-checks.  An unmatched file is a visible gap somebody can
fill.  When tuning, move the thresholds -- never remove the margin.

**Probed duration is the strongest signal available**, which is why Probe has
to run before Match rather than beside it.  Title text alone cannot separate
the 1961 and 1998 versions of the same story; a runtime within a few minutes
usually can.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field

from .parse import Guess

# --------------------------------------------------------------- the weights
# Starting values, deliberately in one table so they can be argued with.  The
# values a run actually used are stamped into matched_meta, so a run that
# produced bad results can be explained rather than guessed at.
#
# **The headroom invariant.**  A perfect candidate scores
# 0.50 + 0.25 + 0.20 + 0.10 + 0.05 = 1.10, leaving 1.10 - 0.72 = 0.38 of
# headroom above the accept bar.  A signal's real influence is its *swing* --
# the bonus it forfeits plus the penalty it takes, because when it disagrees
# both happen at once -- and any swing larger than the headroom is not a
# weight but a veto: whatever else agrees, the file is refused.  A term that
# fires on evidence (two stated years contradicting each other) has earned
# the right to be decisive.  A term that fires on an assumption -- a kind the
# parser never stated, a series runtime compared to an episode's duration --
# may only rank, never refuse on its own.  No penalty reachable from a
# defaulted field may exceed the headroom; selftest asserts the arithmetic so
# the invariant fails the build rather than a review.
#
# W_TITLE_RUN sits outside that 1.10 on purpose: it is a property of the
# READING (the folder pass vouched for the title), not of the file, and it
# has no penalty arm, so it widens nothing the invariant guards.

W_TITLE_PRIMARY = 0.50      # exact normalised primary/original title
W_TITLE_AKA = 0.35          # exact normalised alternate title
W_TITLE_RUN = 0.10          # the title is the shared prefix of a numbered
                            # run of siblings (Guess.run_size): the folder
                            # vouches for it.  A yearless title against a
                            # catalogue row with no runtime sits at ~0.64 --
                            # exactly where *Extras*, *Movies* and *Specials*
                            # sit, and the bar is right to refuse those.  What
                            # separates *Outlaw Star* from *Extras* is 26
                            # siblings numbered 01-26, and this is that
                            # evidence.  Bonus only, so its swing is 0.10:
                            # it can lift, never veto.  Holds the same number
                            # as W_KIND_AGREES for the same reason -- a second
                            # observation agreeing -- and is named apart so
                            # either can be tuned alone
W_YEAR_EXACT = 0.25
W_YEAR_NEAR = 0.12          # within one year
P_YEAR_WRONG = -0.30        # off by more than two, both known -- evidence,
                            # so its 0.55 swing over the headroom is earned
W_RUNTIME_OK = 0.20
P_RUNTIME_WRONG = -0.25         # film vs film runtime: the same quantity
P_RUNTIME_WRONG_EPISODE = 0.00  # episode duration vs series runtime: not --
                                # see _runtime_signal for why the bonus stays
W_KIND_AGREES = 0.10        # the parser said "tv" and the catalogue agrees
P_KIND_CONTRADICTED = -0.35 # the parser said "tv", the catalogue says film:
                            # a file that parses as an episode cannot be a
                            # film -- true in that direction only
W_KIND_FILM_PRIOR = 0.10    # the parser said nothing; a standing assumption
                            # about a library that is mostly films.  Holds the
                            # same number as W_KIND_AGREES and means something
                            # different -- named apart so either can be tuned
                            # without disturbing the other
P_KIND_UNLIKELY = -0.10     # the parser said nothing and the row is TV: a
                            # prior, sized to rank (swing 0.20 < headroom),
                            # never to veto.  0.00 was measured and is worse:
                            # it invents wrong matches that -0.10 keeps out
W_POPULARITY = 0.05         # log-scaled tiebreak, capped

#: Runtime tolerance: the larger of five minutes and 8% of the catalogue's
#: figure.  Five minutes covers credits and PAL speed-up on short films; the
#: percentage takes over for anything feature-length.
RUNTIME_ABS_MIN = 5.0
RUNTIME_REL = 0.08
RUNTIME_WRONG_REL = 0.25


@dataclass
class Scored:
    tconst: str
    score: float
    media_kind: str | None
    year: int | None
    reasons: list[str] = field(default_factory=list)


@dataclass
class Decision:
    tconst: str | None
    score: float
    method: str                      # exact | scored | pinned
    reason: str                      # why it was rejected, when tconst is None
    candidates: list[Scored] = field(default_factory=list)

    @property
    def accepted(self) -> bool:
        return self.tconst is not None


def _row_end_year(row) -> int | None:
    """`end_year` if this index has the column, else ``None``.

    An index built before `schema.INDEX_VERSION` 2 has no such column, and
    `sqlite3.Row` raises rather than returning ``None`` for a name it does not
    hold.  `index.is_current` should already have forced a rebuild; this is the
    belt to that braces, because the failure it prevents is an exception in the
    middle of a forty-minute run.
    """
    try:
        return row["end_year"]
    except (IndexError, KeyError):
        return None


def _year_delta(guess_year: int, start_year: int, end_year: int | None,
                media_kind: str | None) -> int:
    """How far the guess's year is from the candidate's, in years.

    **A series is a range and a film is a point, and treating a series as a
    point was costing real matches.**  IMDb files whole sub-series as seasons
    of one parent: *Sword Art Online: Alicization* (2018) and *Alicization -
    War of Underworld* (2019) are seasons 3 and 4 of a row stamped 2012, and
    *Haikyuu!!: To the Top* (2020) is season 4 of a row stamped 2014.  Both are
    carried verbatim in IMDb's own aka list, so the title matched at
    ``W_TITLE_AKA`` -- and then took ``P_YEAR_WRONG`` for being six years off
    its parent's first year, landing near 0.19 against a 0.72 bar.

    Inside ``[start_year, end_year]`` the distance is zero: the folder's year
    is a year the series was on the air, which is agreement, not error.

    **Films are untouched.** A film has no end year worth the name, and
    widening this for them would make every sequel year-blind.  Guarded on
    ``media_kind == "tv"`` and on ``end_year`` actually being present and not
    before the start.
    """
    if (media_kind == "tv" and end_year
            and int(end_year) >= start_year
            and start_year <= guess_year <= int(end_year)):
        return 0
    return abs(start_year - guess_year)


def _runtime_signal(guess_seconds: float | None, catalogue_min: int | None,
                    *, is_episode: bool = False) -> tuple[float, str]:
    """The runtime term, and the one place it matters *what* is compared.

    For a film, a probed duration and a catalogue runtime are the same
    quantity, and the dead band between tolerance and 25% absorbs credits and
    frame-rate variance; beyond it the penalty is earned.

    For an episode they are different quantities: the catalogue stores one
    ``runtime_min`` per *title*, which for a series is a typical episode
    length -- 23 for a half-hour cartoon whose files run 11, 11 for a show
    whose episodes run 22, or plain garbage.  Comparing an episode's duration
    against it and penalising the difference fails whole series at a time, so
    the mismatch penalty is zero for episodes.  The BONUS stays, asymmetric on
    purpose: a duration that lands inside tolerance of the series figure is
    weak positive evidence the file is an episode of this show, and it is what
    breaks the margin tie between two same-named series; a duration that
    misses says nothing, because the figure is unreliable at episode
    granularity (double-length slots, ad-inclusive runtimes, junk rows).
    """
    if not guess_seconds or not catalogue_min:
        return 0.0, ""
    observed = guess_seconds / 60.0
    delta = abs(observed - catalogue_min)
    tolerance = max(RUNTIME_ABS_MIN, catalogue_min * RUNTIME_REL)
    if delta <= tolerance:
        return W_RUNTIME_OK, f"runtime {observed:.0f}≈{catalogue_min}"
    if delta > catalogue_min * RUNTIME_WRONG_REL:
        if is_episode:
            return (P_RUNTIME_WRONG_EPISODE,
                    f"runtime {observed:.0f}≠{catalogue_min}·ep")
        return P_RUNTIME_WRONG, f"runtime {observed:.0f}≠{catalogue_min}"
    return 0.0, ""


def score_candidate(guess: Guess, row: sqlite3.Row,
                    duration_s: float | None) -> Scored:
    """One candidate, scored.  Reasons are kept for the parked-file record."""
    reasons: list[str] = []

    weight = float(row["match_weight"] or 1.0)
    if weight >= 0.9:
        score = W_TITLE_PRIMARY
        reasons.append("title")
    else:
        score = W_TITLE_AKA
        reasons.append("aka")
    # `numbered_folder` only reports a run of MIN_RUN or more, so a set
    # ``run_size`` is already a run worth the name; the scorer does not
    # re-judge the folder pass, it credits it.
    if guess.run_size:
        score += W_TITLE_RUN
        reasons.append("run")

    cat_year = row["year"]
    if guess.year and cat_year:
        delta = _year_delta(guess.year, int(cat_year), _row_end_year(row),
                            row["media_kind"])
        if delta == 0:
            score += W_YEAR_EXACT
            reasons.append("year=")
        elif delta <= 1:
            score += W_YEAR_NEAR
            reasons.append("year~")
        elif delta > 2:
            score += P_YEAR_WRONG
            reasons.append("year!")

    runtime_delta, runtime_reason = _runtime_signal(
        duration_s, row["runtime_min"], is_episode=(guess.kind == "tv"))
    score += runtime_delta
    if runtime_reason:
        reasons.append(runtime_reason)

    # Four kind arms: evidence when the parser fired, a prior when it did
    # not.  parse.py only ever states "tv" -- there is no code path that
    # produces evidence *for* a movie -- so ``guess.kind is None`` is an
    # assumption about the library, not an observation about the file, and
    # its arm is sized to rank rather than to veto (headroom invariant).
    # Reason tokens: kind= / kind! are the evidence arms, kind~ / kind? the
    # prior arms.
    cat_kind = row["media_kind"]
    if cat_kind:
        if guess.kind == "tv":
            if cat_kind == "tv":
                score += W_KIND_AGREES
                reasons.append("kind=")
            else:
                # A file that parses as an episode cannot be a film.  Strong
                # precisely because the episode patterns in parse.py are
                # unambiguous when they fire at all -- and applied in this
                # direction only.
                score += P_KIND_CONTRADICTED
                reasons.append("kind!")
        else:
            if cat_kind == "tv":
                score += P_KIND_UNLIKELY
                reasons.append("kind?")
            else:
                score += W_KIND_FILM_PRIOR
                reasons.append("kind~")

    votes = int(row["imdb_votes"] or 0)
    if votes > 0:
        score += W_POPULARITY * min(1.0, math.log10(votes + 1) / 6.0)

    return Scored(tconst=str(row["tconst"]), score=round(score, 4),
                  media_kind=cat_kind, year=cat_year, reasons=reasons)


def highest_number(guess: Guess) -> int:
    """The largest episode number the file or its folder claims, or 0.

    ``episode`` may be season-relative (``S02E08``) or absolute inside a
    fan-numbered season (``S24E1158``); ``absolute_episode`` and the folder's
    ``run_extent`` are absolute by construction.  Every one of them is a
    lower bound on how many episodes the series has, so the largest is the
    bound worth asking about.  **Season 0 claims nothing**: it is the
    specials bucket, numbered by the household, and a ``S00E06`` in a
    *Thus Spoke Kishibe Rohan* folder is the sixth JoJo special, not the
    sixth episode of a four-episode OVA -- measured, because it moved two
    placed files before this guard existed.
    """
    if guess.season == 0:
        return 0
    return max(guess.episode or 0, guess.absolute_episode or 0,
               guess.run_extent or 0)


def _season_total(seasons: dict) -> int:
    return sum(int(count or 0) for count, _first, _last in seasons.values())


def can_hold(seasons: dict, guess: Guess) -> bool:
    """Can a series with this season map be what the file claims to be?

    ``seasons`` is `index.Lookup.seasons()` -- ``{season: (count, first, last)}``
    -- and an **empty map means no opinion**, never "no".

    Two questions, and both are one-directional in the way Ian set for the
    season ladder: a series with *fewer* episodes than the file claims cannot
    be it; a series with more is perfectly possible.

    *The season.*  A file claiming ``S02E16`` cannot belong to a series with
    no season 2.  This alone decided *The Gifted*.

    *The count.*  A file claiming episode 291 -- by its own number, by the
    folder's absolute numbering, or by the extent of the numbered run it sits
    in -- cannot belong to a series that has fewer.  This is what separates
    IMDb's two *Dragon Ball Z* rows, 291 episodes against 277, which score
    identically on every other signal.  **The count is asked of the season
    OR of the whole series**, never of the season alone: ``Pokémon · 1997 -
    S24E1158`` is episode 1158 of the series sitting in the twenty-fourth
    folder, and IMDb's season 24 holds 42.  A ceiling on the season would
    throw away 1,335 correctly matched files to catch nothing.
    """
    if not seasons:
        return True
    highest = highest_number(guess)
    if guess.season and guess.episode is not None:
        season = int(guess.season)
        if season not in seasons:
            return False
        count = seasons[season][0]
        if (highest and count is not None and int(count) < highest
                and _season_total(seasons) < highest):
            return False
        return True
    if highest:
        return _season_total(seasons) >= highest
    return True


def _survive_episode_shape(ranked: list, guess: Guess, seasons_for) -> list:
    """Drop series that cannot hold this file -- **but never all of them.**

    Two series called *The Gifted* both started in 2017, both are television,
    and every signal the scorer has is identical for them; the 0.0108 that
    separated them was entirely IMDb's vote count.  One has 29 episodes over
    two seasons and the other 13 over one, so a file claiming ``S02E16``
    cannot belong to the second -- a fact sitting unread in the catalogue.

    **It eliminates rivals, it never parks a file.**  If no series can hold
    the file, every candidate is kept and nothing changes.  That is what
    makes it safe against Ian's own numbering: his One Piece files say season
    20 and IMDb files One Piece as a single season of 1,175, so no series
    qualifies and the rule stands down.  A signal that can only rank, never
    veto -- the headroom invariant read as a rule rather than as arithmetic.

    **The stand-down is judged among the SERIES candidates only.**  The
    first version judged it among all of them, and a film cannot fail a
    question about seasons, so two obscure *One Piece* films always
    "qualified", the stand-down never fired, and the real series was
    eliminated in favour of films that then scored 0.17.  1,172 files parked
    on that alone -- the entire "One Piece parks because it has no year"
    diagnosis of 2026-08-28 was this defect wearing a plausible explanation.
    Films are never eliminated here: they answer to the kind term.
    """
    if seasons_for is None or guess.kind != "tv":
        return ranked
    series = [c for c in ranked if c.media_kind == "tv"]
    holders = [c for c in series if can_hold(seasons_for(c.tconst), guess)]
    if not holders or len(holders) == len(series):
        return ranked
    keep = {c.tconst for c in holders}
    for c in holders:
        c.reasons.append("holds=")
    return [c for c in ranked if c.media_kind != "tv" or c.tconst in keep]


def decide(guess: Guess, rows: list[sqlite3.Row], duration_s: float | None,
           accept_score: float, accept_margin: float,
           keep: int = 5, seasons_for=None) -> Decision:
    """Score every candidate and apply both bars.

    Candidates for the same title arrive more than once when its primary title
    and an aka both normalise to the same string; only the best score for each
    ``tconst`` survives, or the margin test would compare a film against
    itself and always pass.

    ``seasons_for`` is optional and is ``index.Lookup.seasons``; when given, a
    candidate that cannot hold the claimed episode is removed before the bars
    are applied.  Optional because `selftest` and every caller that scores
    against a hand-built row list has no index to ask.
    """
    if not guess.is_usable():
        return Decision(None, 0.0, "", "unparsed")
    if not rows:
        return Decision(None, 0.0, "", "no_candidate")

    best_per_title: dict[str, Scored] = {}
    for row in rows:
        scored = score_candidate(guess, row, duration_s)
        current = best_per_title.get(scored.tconst)
        if current is None or scored.score > current.score:
            best_per_title[scored.tconst] = scored

    ranked = sorted(best_per_title.values(), key=lambda s: s.score, reverse=True)
    ranked = _survive_episode_shape(ranked, guess, seasons_for)
    top = ranked[0]
    runner_up = ranked[1].score if len(ranked) > 1 else 0.0
    shortlist = ranked[:keep]

    if top.score < accept_score:
        return Decision(None, top.score, "", "below_score", shortlist)
    if len(ranked) > 1 and (top.score - runner_up) < accept_margin:
        return Decision(None, top.score, "", "below_margin", shortlist)

    method = "exact" if len(ranked) == 1 and top.score >= accept_score else "scored"
    return Decision(top.tconst, top.score, method, "", shortlist)
