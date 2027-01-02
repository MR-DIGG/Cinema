"""The child process.  ``python -m app.local_data.worker --stage scan``

Runs exactly one stage per invocation -- three buttons, three runs -- and
narrates it on stdout.  Imports no Qt, holds no window, and can be run from a
terminal on its own, which is the intended way to debug a run that went wrong
because the readout in the app shows exactly the same lines.

    python -m app.local_data.worker --stage scan
    python -m app.local_data.worker --stage probe --jobs 6
    python -m app.local_data.worker --stage match
    python -m app.local_data.worker --stage all          # for terminal use
    python -m app.local_data.worker --add-root D:\\Media  # config, then exit
    python -m app.local_data.worker --list-roots

Exit codes are part of the contract with the parent:

    0  finished
    1  failed
    2  cancelled
    3  unavailable -- a precondition is missing (no roots, no catalogue, no
       ffprobe).  Distinct from "failed" because the readout should explain
       what to do rather than point at a log.

**Cancellation is a flag set by a reader thread on stdin.**  A thread in the
child is free -- there is no event loop here to protect -- so the long loops
check a boolean instead of polling a pipe.
"""

from __future__ import annotations

import argparse
import dataclasses
import re
import sqlite3
import sys
import threading
import traceback
from pathlib import Path

from . import config as config_mod
from . import paths, probe, protocol, scan, schema
from . import search_names, store
from .match import folder_pass as match_folder_pass
from .match import index as match_index
from .match import parse as match_parse
from .match import resolve as match_resolve
from .match import second_look as match_second_look
from .match import write as match_write
from .protocol import Cancelled, Emitter, JobState

EXIT_OK, EXIT_FAILED, EXIT_CANCELLED, EXIT_UNAVAILABLE = 0, 1, 2, 3


class Unavailable(RuntimeError):
    """A precondition is missing.  The message is shown to the user verbatim."""


class CancelFlag:
    """Set from stdin by a reader thread; read by every long loop."""

    def __init__(self) -> None:
        self._set = threading.Event()

    def __call__(self) -> bool:
        return self._set.is_set()

    def set(self) -> None:
        self._set.set()

    def watch_stdin(self) -> None:
        """Daemon-read stdin, waiting for a ``cancel`` message.

        **End of input is not cancellation.**  It is tempting -- a closed stdin
        usually means the parent is gone -- but it also happens every time the
        worker is run from a script or with stdin redirected from /dev/null,
        and a cancel-on-EOF makes those runs stop before they start.  Only an
        explicit message cancels; the parent kills the child if it is ignored.
        """
        def loop() -> None:
            try:
                for line in sys.stdin:
                    msg = protocol.decode(line)
                    if msg and msg.get("t") == protocol.CANCEL:
                        self.set()
                        return
            except Exception:                        # noqa: BLE001
                pass

        threading.Thread(target=loop, name="cancel-watch", daemon=True).start()


def decide_readings(readings, candidates_for, duration_s: float | None,
                    accept_score: float, accept_margin: float,
                    seasons_for=None):
    """Try each reading in order; the first that clears both bars wins.

    The primary is tried first and wins whenever it succeeds, so no file the
    current parser places can change; the fallbacks run only where the file
    would otherwise park.  Retries are allowed after ``no_candidate``,
    ``unparsed`` and ``below_score`` -- the title we read is not one the
    catalogue knows, and reading the path differently is a reasonable
    response.  A ``below_margin`` result halts the chain for every reading
    that would SUBSTITUTE: it means the title we read is a title the
    catalogue knows twice and we cannot tell which, and swapping in a vaguer
    reading would not resolve that ambiguity, it would replace a known
    ambiguity with an unexamined confidence.

    **A reading that ADDS is not vaguer, and is let through.**  The same
    normalised title with a year or a kind the halted reading did not state
    is the same question asked with more evidence, and more evidence is the
    only thing that can honestly settle a margin.  ``One Piece/Season 01 -
    East Blue/One Piece · 1999 - S01E01.mkv`` reads *One Piece* from the
    folder with no year, ties two catalogue rows at 0.85 and 0.80, and the
    reading that cuts the filename carries the 1999 that decides it -- the
    exact reading §11.4.6 says exists for this, which the old halt never
    reached.  ``Grimm · 2011 - Extras/`` is the kind case: the extras folder
    reading states no kind and ties two obscure films; the series-folder
    reading states ``tv`` and the series wins outright.  Measured before it
    shipped: 1,082 files, and no placed file moved.  A reading with a
    different title stays halted, whatever else it adds.

    Returns ``(decision, guess)``.  When nothing wins, they are the PRIMARY
    reading's decision and guess: the park record is a debugging artefact for
    a human, and it should describe the reading that was supposed to work
    rather than the last one tried.
    """
    primary = None
    halted = None
    for reading in readings:
        if halted is not None and not _adds_evidence(reading, halted):
            continue
        decision = match_resolve.decide(
            reading, candidates_for(reading.norm_title),
            duration_s, accept_score, accept_margin,
            seasons_for=seasons_for)
        if primary is None:
            primary = (decision, reading)
        if decision.accepted:
            return decision, reading
        if decision.reason == "below_margin":
            halted = reading
    return primary


def pinned_reading(readings):
    """The reading a pinned file is placed with.

    A pin answers WHICH title; it says nothing about which episode, and the
    primary reading is often the one that could not say either -- that is
    usually why the file was pinned.  ``[DB]Shokugeki no Souma_-_01_`` reads
    as an absolute 1 in reading 1 and as episode 1 only in the folder pass's
    reading; placing it by reading 1 would put a season on it and no episode,
    and the renamer would have nothing to name it by.  So the first reading
    that states the most -- season and episode -- wins, and the primary
    wins a tie.

    **The role stays the primary's when the primary says ``extra``.**  The
    role comes from the folder the file sits in, and the folder pass hands
    every numbered run ``role="episode"`` -- forty creditless openings in an
    ``NC/`` folder are a numbered run too, and they are not episodes.
    """
    primary = readings[0]

    def stated(r):
        # Season and episode count equally; a bare number is worth less
        # than either, and the primary wins every tie -- `[drgn] Sailor
        # Moon R - 05` has its season in reading 1 and its episode in the
        # run's reading, and taking the run's reading for the episode would
        # throw the season away.  `numbered_by_run` fills the episode in
        # afterwards from the run.
        return ((r.season is not None) + (r.episode is not None)
                + 0.5 * (r.absolute_episode is not None))

    chosen = max(readings, key=stated)      # max keeps the first of a tie
    if chosen is not primary and primary.role == "extra":
        chosen = dataclasses.replace(chosen, role="extra")
    return chosen


def numbered_by_run(guess, readings):
    """A bare number becomes the episode when the folder's run says it is one.

    ``[drgn] Sailor Moon R - 05`` in ``s2-) Sailor Moon R/`` parses as season
    2 and an *absolute* 5, because a dash-number carries no season and the
    parser cannot know that ``My Hero Academia - 14`` in ``Season 02/`` is
    the series' fourteenth.  The folder can: Sailor Moon R's run starts at 1
    and My Hero Academia's at 14.  `folder_pass.number_episodes` already
    records that verdict -- a run that starts at 1 gives its reading an
    ``episode``, a run that starts high an ``absolute_episode`` -- so a
    winning reading with no episode borrows the run reading's, and otherwise
    keeps its bare number.  456 placed episodes carried a season and no
    number before this.

    **The run's number wins over the reading's own, when they differ.**
    ``[Anime Time] One Piece - 0160 - 10' Survival Rate!`` reads a bare 10
    off the title; the run of 206 siblings reads 160 from the template
    position, and the template is the better witness.

    Provenance, not arithmetic, on purpose: bounding the number by the
    catalogue season's count was tried first and promoted My Hero
    Academia's 14-25 into season 2's episodes 14-25.
    """
    if guess.episode is not None:
        return guess
    for r in readings:
        if r.run_extent and r.episode is not None:
            return dataclasses.replace(guess, episode=int(r.episode))
    return guess


def films_have_no_episodes(placements: dict, titles: dict) -> int:
    """A film has no seasons and no episodes, whatever the folder said.

    Rule matches never arrive here with one -- a reading that says "tv"
    contradicts a film at P_KIND_CONTRADICTED -- but a pinned file is placed
    by its most informative reading, and ``[Anime Time] One Piece Movie 01``
    sits in a numbered run of fifteen films.  And a film's own file is its
    main copy: ``Specials/`` made every One Piece TV special an *extra* of
    itself, a title with no main file at all.  Returns how many rows changed.
    """
    changed = 0
    for tconst, rows in placements.items():
        meta = titles.get(tconst)
        if meta is None or meta.get("media_kind") == "tv":
            continue
        for row in rows:
            before = (row.get("season_number"), row.get("episode_number"),
                      row.get("file_role"))
            row["season_number"] = None
            row["episode_number"] = None
            row["absolute_episode"] = None
            if row.get("file_role") in ("episode", "extra"):
                row["file_role"] = "main"
            if before != (None, None, row["file_role"]):
                changed += 1
    return changed


def series_leftovers_are_extras(placements: dict, titles: dict) -> int:
    """On a series, a file that is not marked anything is an extra.

    Ian's rule, 2026-09-04, and it replaces a folder vocabulary that could
    never be complete: `Memorial [from hark0n's release]/`, `OVA/`,
    `Jukebox,Karaokemon,Pokerap/`, the interviews and menus in a
    `+ Extras` folder that also holds the episodes.  A file placed on a
    series with no season, no episode and no bare number did not parse as
    an episode of anything, and calling it a *main* copy makes the series
    read as having eight copies of itself.  Files that claimed a season or
    a number keep their role: `Megalobox - 05` is an episode that the run
    threshold happened to miss, not an extra; a season alone is not a mark,
    because a folder hands its season to the openings and interviews filed
    beside the episodes.  Returns how many changed.

    **Only where the title has episodes in the library.**  IMDb files *A
    Very Murray Christmas* and *Harry Potter 20th Anniversary* as
    television; each is one flat file in the film archive and that file is
    its main copy, not an extra of a series that is not there.
    """
    changed = 0
    for tconst, rows in placements.items():
        meta = titles.get(tconst)
        if meta is None or meta.get("media_kind") != "tv":
            continue
        if not any(r.get("file_role") == "episode" for r in rows):
            continue
        for row in rows:
            # A season alone is not a mark: a folder pin stamps its season
            # on the interviews beside the episodes, and `OP & END.mkv` in
            # `s2-) Sailor Moon R/` inherits season 2 from the folder.  The
            # mark is a number.
            if (row.get("file_role") in ("main", "episode")
                    and row.get("episode_number") is None
                    and not row.get("absolute_episode")):
                row["file_role"] = "extra"
                changed += 1
    return changed


def extras_folder_holds_extras(placements: dict, titles: dict,
                               folders_by_file: dict, report=None) -> int:
    """A file in a `Show · Year - Season 00` folder is an extra unless its
    own name says `S00Enn`.  §11.4.13.10.

    That folder is the one §23b's renamer made for the files a person or a
    rule had already called extras; a bare `NCOP - 01` or a `5x07` in a
    featurette's name there is a number on an extra, not an episode, and
    reading it as one would put a creditless opening on top of the real
    first episode.  Returns how many rows changed.
    """
    changed = 0
    for tconst, rows in placements.items():
        meta = titles.get(tconst)
        if meta is None or meta.get("media_kind") != "tv":
            continue
        for row in rows:
            if row.get("file_role") != "episode":
                continue
            where = folders_by_file.get(row.get("file_id"))
            if where is None:
                continue
            folder = str(where[1]).rsplit("/", 1)[-1]
            if not folder.endswith(" - Season 00"):
                continue
            season, episode = row.get("season_number"), row.get("episode_number")
            if season == 0 and episode is not None:
                continue
            row["file_role"] = "extra"
            row["season_number"] = 0
            row["episode_number"] = None
            row["absolute_episode"] = None
            changed += 1
    if report and changed:
        report("extras folder: %d numbered file(s) kept as extras" % changed)
    return changed


def absolute_episodes_placed(placements: dict, titles: dict,
                             episodes_of: dict, report=None,
                             folders_by_file=None, run_folders=None,
                             season_pinned=None) -> int:
    """A bare number becomes a season and an episode, by the catalogue's own
    episode list.  §11.4.13.10.

    `numbered_by_run` settles the number when the run starts at 1; a run
    that starts at 14 or 89 is the series' absolute numbering, and until
    this rule the file kept its season and no episode -- 186 of them.
    ``episodes_of`` is ``{tconst: {(season, episode)}}`` from
    `write.episode_map`, and three readings are tried, strongest first:

    *The series numbers its episodes straight through* -- One Piece's season
    2 starts at 63 on IMDb -- so an absolute 63 is whichever season holds 63.
    The same reading re-seasons an episode the folder pass put in the wrong
    season, but ONLY when the pair it has is one the catalogue does not:
    `S01E63` on a series with no such episode, and exactly one season that
    has a 63.

    *The series restarts at 1 every season* -- My Hero Academia -- so the
    absolute number is counted through the seasons in order.  Taken only
    when it lands in the season the folder already said, or the folder said
    none.

    *The number is the episode inside the folder's season* -- `Megalobox 2 -
    01` in a folder pinned to season 2 is S02E01, because (2, 1) is an
    episode the catalogue has.  Last, because a bare 14 in a folder that
    says season 2 is S02E14 by this reading and S02E01 by the count, and
    the count is what a run that starts at 14 means.  A number none of the
    three can place stays a bare number, which is the honest outcome.

    **Absence is never evidence.**  A series the catalogue holds no episodes
    for is left exactly as it was.

    **And a number is evidence only where the folder says so.**  With
    ``folders_by_file``, ``run_folders`` (the ``(root_id, folder)`` pairs
    `folder_pass.numbered_folder` read as a numbered run) and
    ``season_pinned`` (the folder keys a person pinned a season to), a bare
    number in any other folder is left bare: `Pokemon Jukebox 2 - 2.B.A.
    Master` in a folder of three is not the second episode of anything.
    """
    changed = 0
    for tconst, rows in placements.items():
        meta = titles.get(tconst)
        if meta is None or meta.get("media_kind") != "tv":
            continue
        eps = episodes_of.get(tconst) or set()
        if not eps:
            continue
        by_season: dict = {}
        for s, e in eps:
            if s is not None and e is not None and int(s) > 0:
                by_season.setdefault(int(s), set()).add(int(e))
        seasons = sorted(by_season)
        continuous = len(seasons) > 1 and all(
            min(by_season[b]) > max(by_season[a])
            for a, b in zip(seasons, seasons[1:]))
        offsets: dict = {}
        total = 0
        for s in seasons:
            offsets[s] = total
            total += max(by_season[s])
        for row in rows:
            if row.get("file_role") != "episode":
                continue
            s0 = row.get("season_number")
            e0 = row.get("episode_number")
            if e0 is not None:
                # placed already; re-seasoned only when the pair is not in
                # the catalogue and the series' straight numbering names
                # exactly one season that has it
                if (continuous and s0 is not None
                        and (int(s0), int(e0)) not in eps):
                    hits = [s for s in seasons if int(e0) in by_season[s]]
                    if len(hits) == 1 and hits[0] != int(s0):
                        row["season_number"] = hits[0]
                        changed += 1
                continue
            n = row.get("absolute_episode")
            if not n:
                continue
            if folders_by_file is not None:
                where = folders_by_file.get(row.get("file_id"))
                if where is None:
                    continue
                key = (where[0], where[1])
                if key not in (run_folders or set()) and \
                        "%s/%s" % key not in (season_pinned or set()):
                    continue
            n = int(n)
            if continuous:
                hits = [s for s in seasons if n in by_season[s]]
                if len(hits) == 1:
                    row["season_number"], row["episode_number"] = hits[0], n
                    changed += 1
                    continue
            placed = False
            for s in seasons:
                lo = offsets[s]
                hi = lo + max(by_season[s])
                if lo < n <= hi:
                    e = n - lo
                    if e in by_season[s] and (s0 is None or int(s0) == s):
                        row["season_number"], row["episode_number"] = s, e
                        changed += 1
                        placed = True
                    break
            if placed:
                continue
            # Last: the number is the episode inside the folder's season.
            # Last, not first, because a bare 14 in a folder that says
            # season 2 is S02E14 by this reading and S02E01 by the count --
            # and the count is what a run that starts at 14 means.
            if s0 is not None and (int(s0), n) in eps:
                row["episode_number"] = n
                changed += 1
    if report and changed:
        report("absolute numbering: %d file(s) given a season and episode" % changed)
    return changed


def continuation_folders(placements: dict, folders_by_file: dict,
                         seasons_for, report=None) -> int:
    """Two folders, one season, both numbered from 1: the second continues.

    `Shokugeki no Souma San no Sara` holds episodes 1-12 of season 3 and
    `Shokugeki no Souma San no Sara - Tootsuki Ressha-hen` holds 1-12 as
    well -- the second cour, which IMDb numbers 13-24.  The folder whose
    name EXTENDS the other's is the continuation, and its numbers are
    raised by the first folder's last episode -- only when the catalogue's
    season is big enough to hold them both, so a genuine pair of copies is
    never renumbered into a season that does not exist.  §11.4.13.10.
    """
    changed = 0
    for tconst, rows in placements.items():
        by_folder: dict = {}
        for row in rows:
            if row.get("file_role") != "episode" or row.get("episode_number") is None:
                continue
            where = folders_by_file.get(row.get("file_id"))
            if where is None:
                continue
            by_folder.setdefault((where[0], where[1], row.get("season_number")),
                                 []).append(row)
        if len(by_folder) < 2:
            continue
        seasons = seasons_for(tconst) or {}
        keys = sorted(by_folder, key=lambda k: len(k[1]))
        for i, first in enumerate(keys):
            for second in keys[i + 1:]:
                if first[0] != second[0] or first[2] != second[2] or first[2] is None:
                    continue
                if not second[1].lower().startswith(first[1].lower()):
                    continue
                a_eps = sorted(int(r["episode_number"]) for r in by_folder[first])
                b_eps = sorted(int(r["episode_number"]) for r in by_folder[second])
                if a_eps[0] != 1 or b_eps[0] != 1:
                    continue
                count = (seasons.get(int(first[2])) or (None, None, None))[0]
                if not count or int(count) < a_eps[-1] + b_eps[-1]:
                    continue
                for row in by_folder[second]:
                    row["episode_number"] = int(row["episode_number"]) + a_eps[-1]
                    changed += 1
    if report and changed:
        report("continuation folders: %d file(s) renumbered" % changed)
    return changed


_SEASON_IN_FOLDER_RE = re.compile(r"(?:^|[\s._-])(?:season|series|s)[\s._-]*(\d{1,2})(?!\d)", re.I)


def household_numbers_straight(rows, folders_by_file) -> bool:
    """Does the household number this series' episodes straight through?

    Read off the season folders whose NAME says their season: if season 2's
    folder holds 63-77 while season 1's holds 1-62, the numbers are
    absolute and one number names one episode; if both hold 1-10, they are
    not.  A series with one such folder, or none, is straight by default.
    Copies in folders that say no season (`Episode 001-206 Uncropped`) do
    not count, which is the point of reading the names.
    """
    ranges: dict = {}
    for row in rows:
        if row.get("file_role") != "episode" or row.get("episode_number") is None:
            continue
        season = row.get("season_number")
        where = folders_by_file.get(row.get("file_id"))
        if season is None or where is None:
            continue
        name = str(where[1]).rsplit("/", 1)[-1]
        m = _SEASON_IN_FOLDER_RE.search(name)
        if m is None or int(m.group(1)) != int(season):
            continue
        lo, hi = ranges.get(int(season), (None, None))
        e = int(row["episode_number"])
        ranges[int(season)] = (e if lo is None else min(lo, e),
                               e if hi is None else max(hi, e))
    seasons = sorted(ranges)
    return all(ranges[b][0] > ranges[a][1] for a, b in zip(seasons, seasons[1:]))


def _adds_evidence(reading, halted) -> bool:
    """Same title, and something stated that the halted reading did not.

    A year, a kind, or a larger episode claim -- the folder pass's reading
    carries the run's extent, which is what lets the count question
    (`resolve.can_hold`) separate two same-named series that tied on
    everything else.
    """
    if reading.norm_title != halted.norm_title:
        return False
    return ((reading.year is not None and halted.year is None)
            or (reading.kind is not None and halted.kind is None)
            or (match_resolve.highest_number(reading)
                > match_resolve.highest_number(halted)))


def _present_count(conn: sqlite3.Connection) -> int:
    """How many files Scan currently believes are on disk.

    The denominator behind every "nothing to do" sentence in this module, kept
    in one place so two of them cannot disagree about what "present" counts.
    """
    return conn.execute(
        "SELECT COUNT(*) FROM local_file WHERE presence = 'present'"
    ).fetchone()[0]


class Run:
    def __init__(self, args: argparse.Namespace) -> None:
        self.em = Emitter()
        self.cancel = CancelFlag()
        self.args = args
        self.layout = paths.Layout(args.data_dir)
        self.layout.ensure()
        self.cfg = config_mod.load(self.layout.config)
        if args.jobs:
            self.cfg.probe_jobs = max(1, args.jobs)

    def _check(self) -> None:
        if self.cancel():
            raise Cancelled()

    # ------------------------------------------------------------- preflight
    def preflight(self, stage: str) -> None:
        self.em.step(protocol.STEP_PREFLIGHT, protocol.START)
        self.em.log(f"data folder: {self.layout.root}")

        if not self.cfg.roots:
            raise Unavailable(
                "No root folders are configured. Add one under Root folders "
                "in Manage Data (or run --add-root) before scanning.")

        if stage in (protocol.STAGE_PROBE, protocol.STAGE_MATCH):
            if not self.layout.local_db.exists():
                raise Unavailable(
                    "Nothing has been scanned yet. Run Scan first.")

        if stage == protocol.STAGE_MATCH:
            if not self.layout.online_db.exists():
                raise Unavailable(
                    f"The catalogue is not there ({self.layout.online_db.name}). "
                    f"Fetch the catalogue before matching.")

        self.em.step(protocol.STEP_PREFLIGHT, protocol.END)

    # ------------------------------------------------------------------ scan
    def stage_scan(self) -> dict:
        conn = store.open_local(self.layout.local_db)
        try:
            epoch = store.next_epoch(conn)
            self.em.step(protocol.STEP_SCAN_WALK, protocol.START)

            def on_progress(found: int, note: str) -> None:
                self.em.progress(protocol.STEP_SCAN_WALK, found, None,
                                 unit="files", note=note)

            counts = scan.run(
                conn, self.cfg, epoch,
                report_progress=on_progress,
                report_log=self.em.log,
                should_cancel=self.cancel,
            )
            self.em.step(protocol.STEP_SCAN_WALK, protocol.END)

            self.em.step(protocol.STEP_SCAN_MOVES, protocol.START)
            self.em.step(protocol.STEP_SCAN_MOVES, protocol.END)
            self.em.step(protocol.STEP_SCAN_SWEEP, protocol.START)
            self.em.step(protocol.STEP_SCAN_SWEEP, protocol.END)

            self.em.log(
                f"{counts.found:,} video files · {counts.added:,} new · "
                f"{counts.changed:,} changed · {counts.moved:,} moved · "
                f"{counts.missing:,} now missing · {counts.skipped:,} skipped")
            if counts.roots_unreachable:
                self.em.log(f"{counts.roots_unreachable} root(s) unreachable — "
                            f"their files were left untouched", level="warn")
            return counts.as_dict()
        finally:
            conn.close()

    # ----------------------------------------------------------------- probe
    def _probe_nothing_to_do(self, conn: sqlite3.Connection) -> str:
        """Why the plan is empty, as a sentence.

        Three different situations produce no work, and they want three
        different answers -- an empty library is not the same as a library
        that is already done, and telling a user "nothing to probe" when the
        real answer is "you have not scanned anything" sends them back to
        press the same button again.
        """
        present = _present_count(conn)
        if present == 0:
            return ("Nothing to probe — no files are recorded as present. "
                    "Run Scan first.")
        when = store.get_local_meta(conn, "last_probe_at", "") or ""
        stamp = f" (last probed {when})" if when else ""
        return (f"Nothing to probe — all {present:,} present file(s) already "
                f"have current ffprobe data{stamp}. Use Re-probe all, or "
                f"--force, to read them again.")

    def stage_probe(self) -> dict:
        conn = store.open_local(self.layout.local_db)
        try:
            self.em.step(protocol.STEP_PROBE_PLAN, protocol.START)
            try:
                exe = probe.find_ffprobe(self.cfg, self.layout.root)
            except probe.ProbeUnavailable as exc:
                raise Unavailable(str(exc)) from exc
            self.em.log(f"ffprobe: {exe}")

            # Before the plan, so a rule change reaches the rows that need
            # no re-probe -- see `probe.reclassify`.
            reclassified = probe.reclassify(conn)
            if reclassified:
                self.em.log(f"{reclassified:,} file(s) re-classed from their "
                            f"stored width and height")
            todo = probe.plan(conn, force=self.args.force)
            self.em.step(protocol.STEP_PROBE_PLAN, protocol.END)

            if not todo:
                # An empty plan is the *success* case for a library that has
                # not changed, and it used to be reported as "0 file(s) need
                # probing" followed by "Probe finished — 0 ok · 0 skipped".
                # Every number in that is a zero, so it reads as a stage that
                # failed to start rather than one with nothing to do, and the
                # press that produced it looks like a dead button.  Say what
                # is already true instead, and name the way to override it.
                self.em.log(self._probe_nothing_to_do(conn), level="notice")
                return {"already_probed": _present_count(conn)}

            self.em.log(f"{len(todo):,} file(s) need probing")

            roots = {r.root_id: r.resolved() for r in self.cfg.roots}

            self.em.step(protocol.STEP_PROBE_RUN, protocol.START)

            def on_progress(done: int, total: int, note: str) -> None:
                self.em.progress(protocol.STEP_PROBE_RUN, done, total,
                                 unit="files", note=note)

            counts = probe.run(
                conn, self.cfg, exe, todo, roots,
                report_progress=on_progress,
                report_log=self.em.log,
                should_cancel=self.cancel,
            )
            self.em.step(protocol.STEP_PROBE_RUN, protocol.END)
            self.em.log(" · ".join(f"{k} {v:,}" for k, v in counts.items() if v))
            return counts
        finally:
            conn.close()

    # ----------------------------------------------------------------- match
    def _retry_parked(self, parked, guesses, by_file, placements,
                      confidence) -> int:
        """Score the parked files again against a wider index.  Returns wins.

        **`parked` is edited in place**, because a file that places on the
        second pass must not also stay in the parked list -- Window 8 would
        offer a decision about a file that already has one, and
        `matched_unresolved_file` would disagree with `matched_title_file`
        about the same row.

        Only the parked are retried.  A file the first pass placed is not
        re-scored against akas: an alternate title is a weaker claim than the
        primary one that already won, and re-opening a settled decision to a
        weaker signal is how a second pass makes a library worse.
        """
        lookup = match_index.Lookup(self.layout.match_index)
        won = []
        try:
            for record in parked:
                self._check()
                file_id = record["file_id"]
                row = by_file.get(file_id)
                if row is None:
                    continue
                decision, guess = decide_readings(
                    guesses[file_id], lookup.candidates, row["duration_s"],
                    self.cfg.accept_score, self.cfg.accept_margin,
                    seasons_for=lookup.seasons)
                if not decision.accepted:
                    continue
                guess = numbered_by_run(guess, guesses[file_id])
                placements.setdefault(decision.tconst, []).append({
                    "file_id": file_id,
                    "file_role": guess.role,
                    "season_number": guess.season,
                    "episode_number": guess.episode,
                    "absolute_episode": guess.absolute_episode,
                    "part_number": guess.part,
                    "episode_tconst": None,
                    "width": row["width"],
                    "resolution_class": row["resolution_class"],
                    "hdr_format": row["hdr_format"],
                    "size_bytes": row["size_bytes"],
                    "mtime_ns": row["mtime_ns"],
                })
                best = confidence.get(decision.tconst)
                if best is None or decision.score > best[0]:
                    confidence[decision.tconst] = (decision.score,
                                                   decision.method)
                won.append(record)
        finally:
            lookup.close()
        for record in won:
            parked.remove(record)
        return len(won)

    def _second_look(self, parked, guesses, by_file, placements,
                     confidence) -> int:
        """Offer what is still parked to `match.second_look`.  Returns wins.

        `parked` is edited in place, for `_retry_parked`'s reason.  The
        confidence is the bar itself: these files cleared a different test,
        not a higher one, and a title another file matched on its own score
        keeps that score.
        """
        lookup = match_index.Lookup(self.layout.match_index)
        try:
            answers = match_second_look.look(
                [r["file_id"] for r in parked], by_file, guesses, lookup,
                check=self._check)
        finally:
            lookup.close()
        for file_id, (tconst, guess) in answers.items():
            row = by_file[file_id]
            placements.setdefault(tconst, []).append({
                "file_id": file_id,
                "file_role": guess.role,
                "season_number": guess.season,
                "episode_number": guess.episode,
                "absolute_episode": guess.absolute_episode,
                "part_number": guess.part,
                "episode_tconst": None,
                "width": row["width"],
                "resolution_class": row["resolution_class"],
                "hdr_format": row["hdr_format"],
                "size_bytes": row["size_bytes"],
                "mtime_ns": row["mtime_ns"],
            })
            confidence.setdefault(
                tconst, (self.cfg.accept_score, "second_look"))
        parked[:] = [r for r in parked if r["file_id"] not in answers]
        return len(answers)

    def stage_match(self) -> dict:
        built_at = match_index.catalogue_built_at(self.layout.online_db)
        if built_at is None:
            raise Unavailable(
                f"{self.layout.online_db.name} could not be read as a catalogue.")

        conn = store.open_local(self.layout.local_db)
        try:
            files = conn.execute(
                # ``mtime_ns`` is here for build item 27 and nothing else: it
                # is what ``added_at`` falls back to when the previous library
                # has never seen the title, and without it "Recently added"
                # orders four thousand titles by a single shared instant.
                "SELECT file_id, root_id, rel_path, duration_s, width, height, "
                "       resolution_class, hdr_format, size_bytes, mtime_ns "
                "  FROM local_file "
                " WHERE presence = 'present' AND probe_status = 'ok'"
            ).fetchall()
            local_instance = store.get_local_meta(conn, "instance_id", "") or ""
        finally:
            conn.close()

        if not files:
            raise Unavailable(
                "No probed files to match. Run Probe first.")

        by_file = {r["file_id"]: r for r in files}

        # ---- index ---------------------------------------------------------
        self.em.step(protocol.STEP_MATCH_INDEX, protocol.START)
        if match_index.is_current(self.layout.match_index, built_at, tier=1):
            self.em.log("catalogue index is current, reusing it")
        else:
            self.em.log("building the catalogue title index (first run is slow)")

            def on_index(done: int, total: int) -> None:
                self.em.progress(protocol.STEP_MATCH_INDEX, done, total,
                                 unit="titles", note="tier 1")

            n = match_index.build_tier1(
                self.layout.match_index, self.layout.online_db, built_at,
                report_progress=on_index, should_cancel=self.cancel)
            self.em.log(f"index: {n:,} entries")
        self.em.step(protocol.STEP_MATCH_INDEX, protocol.END)

        # ---- parse ---------------------------------------------------------
        # Every plausible reading of each path, primary first.  Only the
        # primary can place a file that places today; the fallbacks are
        # consulted in decide_readings() after the primary has already failed.
        self.em.step(protocol.STEP_MATCH_PARSE, protocol.START)
        guesses: dict[int, list[match_parse.Guess]] = {}
        for i, row in enumerate(files):
            if i % 500 == 0:
                self._check()
                self.em.progress(protocol.STEP_MATCH_PARSE, i, len(files),
                                 unit="files")
            guesses[row["file_id"]] = match_parse.readings(row["rel_path"])
        # A folder is evidence no single filename carries: 291 siblings called
        # `Dragon.Ball.Z.001…291` say that the bare number is an episode, and
        # nothing before this could see more than one file at a time.  It only
        # ever APPENDS readings, so every file the parser already places is
        # untouched (see folder_pass.number_episodes).
        match_folder_pass.number_episodes(
            [(r["file_id"], r["root_id"], r["rel_path"]) for r in files],
            guesses, report=self.em.log)
        self.em.step(protocol.STEP_MATCH_PARSE, protocol.END)

        # ---- resolve -------------------------------------------------------
        build = store.open_matched_build(self.layout.matched_build)
        try:
            # The carry runs BEFORE any scoring and its failure stops the stage,
            # because everything after it ends at ``store.publish`` — an
            # ``os.replace`` over the only copy of the pins, the hand-typed
            # titles and the first-seen dates.  ``Unavailable`` rather than a
            # crash: the sentence names the file to move and is shown in the
            # readout, which is this class's whole contract.
            try:
                previous_added = match_write.carry_forward(
                    build, self.layout.matched_db, report=self.em.log)
            except match_write.CarryForwardError as exc:
                raise Unavailable(str(exc)) from exc
            hands = match_write.load_hand_decisions(build)
            if hands.pin_count or hands.dismissal_count:
                self.em.log("by hand: %d pinned · %d dismissed"
                            % (hands.pin_count, hands.dismissal_count))

            self.em.step(protocol.STEP_MATCH_RESOLVE, protocol.START)
            lookup = match_index.Lookup(self.layout.match_index)
            placements: dict[str, list[dict]] = {}
            parked: list[dict] = []
            confidence: dict[str, tuple[float, str]] = {}
            reading_wins: dict[int, int] = {}
            dismissed = 0
            pinned_files = 0

            try:
                for i, row in enumerate(files):
                    if i % 200 == 0:
                        self._check()
                        self.em.progress(protocol.STEP_MATCH_RESOLVE, i,
                                         len(files), unit="files")

                    file_id = row["file_id"]
                    readings = guesses[file_id]

                    verdict, pinned = hands.decide(
                        file_id, row["root_id"], row["rel_path"])
                    if verdict == "dismissed":
                        # Not matched and **not parked**: a person has already
                        # looked at this file and said it is not a title, so
                        # leaving it in the parked list would offer them the
                        # same decision for ever.  Counted, never silent.
                        dismissed += 1
                        continue
                    if verdict == "pinned":
                        decision = match_resolve.Decision(pinned, 1.0, "pinned", "")
                        guess = pinned_reading(readings)
                        pinned_files += 1
                    else:
                        decision, guess = decide_readings(
                            readings, lookup.candidates, row["duration_s"],
                            self.cfg.accept_score, self.cfg.accept_margin,
                            seasons_for=lookup.seasons)
                        if decision.accepted:
                            reading_wins[guess.reading_no] = (
                                reading_wins.get(guess.reading_no, 0) + 1)

                    if decision.accepted:
                        guess = numbered_by_run(guess, readings)

                    if not decision.accepted:
                        parked.append({
                            "file_id": file_id,
                            "guess_title": guess.title,
                            "guess_year": guess.year,
                            "guess_kind": guess.kind,
                            "reject_reason": decision.reason,
                            "best_score": decision.score,
                            "candidates": [
                                {"tconst": c.tconst, "score": c.score,
                                 "year": c.year, "kind": c.media_kind,
                                 "why": c.reasons}
                                for c in decision.candidates],
                        })
                        continue

                    placements.setdefault(decision.tconst, []).append({
                        "file_id": file_id,
                        "file_role": guess.role,
                        "season_number": guess.season,
                        "episode_number": guess.episode,
                            "absolute_episode": guess.absolute_episode,
                        "part_number": guess.part,
                        "episode_tconst": None,
                        "width": row["width"],
                        "resolution_class": row["resolution_class"],
                        "hdr_format": row["hdr_format"],
                        "size_bytes": row["size_bytes"],
                        "mtime_ns": row["mtime_ns"],
                    })
                    best = confidence.get(decision.tconst)
                    if best is None or decision.score > best[0]:
                        confidence[decision.tconst] = (decision.score, decision.method)
            finally:
                lookup.close()

            # ---- tier 2 -----------------------------------------------
            # **`build_tier2` existed and nothing ever called it.**  The index
            # module documents alternate titles as built "only when tier 1
            # leaves misses"; the decision to build them was never written, so
            # `mindex_entry` held no akas at all and every foreign or
            # sub-series name was `no_candidate` before it was ever scored.
            # That is why *Sword Art Online: Alicization* -- a name IMDb holds
            # verbatim as an aka of tt2250192 -- came back at score 0.0 on 30
            # files, and why §11.4.13.3's year range had nothing to fire on.
            #
            # Built AFTER the first pass and applied only to what parked, which
            # is what the two tiers were for: a library of English-language
            # releases never pays for it, and one that needs it pays once.
            if parked and not match_index.is_current(
                    self.layout.match_index, built_at, tier=2):
                self.em.log("%d file(s) parked — adding alternate titles to "
                            "the index" % len(parked))

                def on_tier2(done: int, total: int) -> None:
                    self.em.progress(protocol.STEP_MATCH_INDEX, done, total,
                                     unit="titles", note="tier 2")

                try:
                    n = match_index.build_tier2(
                        self.layout.match_index, self.layout.online_db,
                        built_at, report_progress=on_tier2,
                        should_cancel=self.cancel)
                    self.em.log(f"index: {n:,} entries with akas")
                except sqlite3.Error as exc:
                    self.em.log("alternate titles could not be indexed (%s); "
                                "keeping the tier 1 result" % exc)
                else:
                    rescued = self._retry_parked(
                        parked, guesses, by_file, placements, confidence)
                    if rescued:
                        self.em.log("%d file(s) placed by an alternate title"
                                    % rescued)

            # ---- second look ------------------------------------------
            # After both tiers, so it is only ever shown what neither could
            # place, and before the seasons, so a folder it places meets the
            # same ladder as any other.  §11.4.13.11.
            if parked:
                found = self._second_look(
                    parked, guesses, by_file, placements, confidence)
                if found:
                    self.em.log("%d file(s) placed by a second look" % found)

            # Now that every file has a tconst -- including the ones the
            # second tier just placed -- the folders can be asked which
            # SEASON they are.  This ran BEFORE the tier-2 retry until
            # 2026-09-04, so a folder rescued by an aka never met the ladder:
            # *Haikyuu!! To The Top* landed on season 1, on top of the real
            # season 1, with its 2020 air year sitting unread.  A folder whose season a person pinned takes it;
            # a folder in a season collision -- the shape every sub-series
            # makes, because `Alicization`'s files say S01E01 and so do the
            # real season 1's -- goes through the air-year ladder.  Everything
            # else is left exactly as it was.
            folders_by_file = {}
            for r in files:
                path = str(r["rel_path"]).replace("\\", "/")
                folder = path.rsplit("/", 1)[0] if "/" in path else ""
                folders_by_file[r["file_id"]] = (
                    r["root_id"], folder, guesses[r["file_id"]][0].year)
            self._folders_by_file = folders_by_file
            seasons_lookup = match_index.Lookup(self.layout.match_index)
            try:
                match_folder_pass.place_seasons(
                    placements, folders_by_file, seasons_lookup.seasons,
                    pinned_seasons=hands.pinned_seasons, report=self.em.log)
            finally:
                seasons_lookup.close()

            self.em.step(protocol.STEP_MATCH_RESOLVE, protocol.END)
            self.em.log(f"{len(placements):,} title(s) matched · "
                        f"{len(parked):,} file(s) parked"
                        + (f" · {dismissed:,} dismissed by hand"
                           if dismissed else ""))
            # One counter per fallback reading, no schema column -- reading
            # 4's rescues cannot be audited without knowing they happened.
            fallback = {n: c for n, c in sorted(reading_wins.items()) if n != 1}
            if fallback:
                self.em.log("fallback readings placed "
                            + " · ".join(f"{c:,} file(s) via reading {n}"
                                         for n, c in fallback.items()))

            # ---- write -----------------------------------------------------
            self._check()
            self.em.step(protocol.STEP_MATCH_WRITE, protocol.START)
            titles = match_write.fetch_titles(
                self.layout.online_db, placements.keys(),
                should_cancel=self.cancel)
            for tconst, (score, method) in confidence.items():
                if tconst in titles:
                    titles[tconst]["match_confidence"] = score
                    titles[tconst]["match_method"] = method

            # A pin names a catalogue row by id, and a later catalogue can drop
            # that row.  ``write_titles`` skips a placement whose title never
            # came back, so without this line a person's decision disappears
            # from the library with nothing said — the failure mode this whole
            # window exists to end.
            absent = [t for t in placements if t not in titles]
            if absent:
                self.em.log(
                    "%d title(s) named by a placement are not in this "
                    "catalogue and their files were dropped: %s"
                    % (len(absent), ", ".join(sorted(absent)[:5])),
                    level="warn")

            films_have_no_episodes(placements, titles)
            series_leftovers_are_extras(placements, titles)
            # The two readings that need the catalogue's own episode list:
            # a bare number placed by it, and a second folder that continues
            # a season's numbering.  After the extras rule, because a file
            # with a bare number is an episode the rule leaves alone, and
            # before the ids, which want the season and episode both.
            try:
                episodes_of = match_write.episode_map(
                    self.layout.online_db, placements.keys())
            except sqlite3.Error as exc:
                self.em.log("episode list: not read (%s); bare numbers stay bare"
                            % exc, level="warn")
                episodes_of = {}
            extras_folder_holds_extras(placements, titles, folders_by_file,
                                       report=self.em.log)
            names_by_folder: dict = {}
            for r in files:
                where = folders_by_file.get(r["file_id"])
                if where is not None and where[1]:
                    names_by_folder.setdefault((where[0], where[1]), []).append(
                        str(r["rel_path"]).replace("\\", "/").rsplit("/", 1)[-1])
            run_folders = {key for key, names in names_by_folder.items()
                           if match_folder_pass.numbered_folder(names)}
            absolute_episodes_placed(
                placements, titles, episodes_of, report=self.em.log,
                folders_by_file=folders_by_file, run_folders=run_folders,
                season_pinned=set(hands.pinned_seasons))
            seasons_lookup = match_index.Lookup(self.layout.match_index)
            try:
                continuation_folders(placements, folders_by_file,
                                     seasons_lookup.seasons, report=self.em.log)
            finally:
                seasons_lookup.close()
            self._resolve_episode_ids(placements, titles, episodes_of)

            by_id = {r["file_id"]: r for r in files}
            for members in placements.values():
                for f in members:
                    row = by_id.get(f["file_id"])
                    if row is not None:
                        f["rel_path"] = row["rel_path"]
                        f["height"] = row["height"]
                        f["duration_s"] = row["duration_s"]

            now = store.utc_now()
            written = match_write.write_titles(
                build, titles, placements, previous_added, now)
            match_write.write_unresolved(build, parked)
            # After ``write_titles``, because it snapshots labels only for
            # titles that got a row — see ``write_wikigenres``.  Its own
            # failure is not the run's: a catalogue built before ``wd_genre``
            # was fetched leaves rails 2 and 4 empty, which is the same state
            # ``matched_title_person`` was in before item 20's first Match.
            try:
                match_write.write_wikigenres(
                    build, self.layout.online_db, titles, placements,
                    report=self.em.log)
            except Exception as exc:
                # **The comment above claims this and now the code does it.**
                # `fetch_owned` swallows `sqlite3.Error` from its queries, but
                # not from `sqlite3.connect` — so a catalogue deleted between
                # `fetch_titles` and here raised straight out of `stage_match`,
                # after `write_titles` had already committed and before
                # `publish`: a Match that had done all its work correctly,
                # failing at the last step over a rail vocabulary.  Rows 2 and
                # 4 are worth exactly one log line, not the run.
                self.em.log("wikigenre: skipped (%s)" % exc)

            # The search index, filled here so the app never has to build it --
            # see ``search_names``.  Same posture and same reasoning as the
            # wikigenre call above: it reads the catalogue, the catalogue is a
            # file a person can delete, and a search bar that has fallen back to
            # substring matching is worth a log line rather than the run.  The
            # app rebuilds it on the next boot if this is skipped.
            try:
                names = search_names.build(build, self.layout.online_db)
                self.em.log("search: %d name(s) indexed" % names)
            except Exception as exc:
                self.em.log("search: index skipped (%s)" % exc)

            store.set_matched_meta(
                build,
                schema_version=str(schema.SCHEMA_VERSION),
                built_at=now,
                catalogue_built_at=built_at,
                local_instance_id=local_instance,
                accept_score=str(self.cfg.accept_score),
                accept_margin=str(self.cfg.accept_margin),
                titles=str(written),
                files_matched=str(sum(len(v) for v in placements.values())),
                files_parked=str(len(parked)),
                files_dismissed=str(dismissed),
                files_pinned=str(pinned_files),
            )
            self.em.step(protocol.STEP_MATCH_WRITE, protocol.END)
            # The second carry (§11.4.6, 2026-09-05): the live file's pins,
            # dismissals and hand-typed titles as they are NOW, not as they
            # were before scoring.  An open Unresolved or Tidy window writes
            # into the live file throughout the run, and ``publish`` below
            # would otherwise replace every one of those decisions with the
            # snapshot from minutes ago.  Inside the ``try`` so the build is
            # still open (autocommit, like every other write to it).
            match_write.carry_again(build, self.layout.matched_db,
                                    report=self.em.log)
        finally:
            build.close()

        self.em.step(protocol.STEP_MATCH_PUBLISH, protocol.START)
        size = store.publish(self.layout.matched_build, self.layout.matched_db)
        self.em.step(protocol.STEP_MATCH_PUBLISH, protocol.END)
        self.em.log(f"published {self.layout.matched_db.name} "
                    f"({size / 1024 / 1024:.1f} MB)")

        return {"titles": written, "parked": len(parked), "bytes": size}

    def _resolve_episode_ids(self, placements: dict, titles: dict,
                             episodes_of: dict | None = None) -> None:
        """Fill ``episode_tconst`` **and ``episode_title``** where season and
        episode both resolved.

        Both come out of ONE lookup rather than two.  §9.7's picker prints the
        episode's name at the head of the meta line, and fetching it separately
        by the id this returns would be a second query that has to agree with
        the first — the exact shape ``Library.still_source`` was rewritten to
        remove.
        """
        wanted = []
        for tconst, files in placements.items():
            for f in files:
                if f.get("season_number") and f.get("episode_number"):
                    wanted.append((tconst, f["season_number"], f["episode_number"]))
        if not wanted:
            return
        found = match_write.episode_tconst_lookup(
            self.layout.online_db, wanted, report=self.em.log)
        # A household season the catalogue does not have -- One Piece's
        # `Season 02 - Entering into the Grand Line`, on a catalogue that
        # files all 1,175 episodes under season 1 -- still names its
        # episode when the number is unique across the catalogue's seasons.
        # The file keeps the household's code; only the id and the title
        # come from the season the catalogue calls it.  §11.4.13.10.
        # -- but only where the household numbers straight through too.
        # *Bee and PuppyCat* has a season 1 of ten shorts and a season 2 of
        # ten episodes on a catalogue that lists only the shorts; its
        # `S02E01` is not the catalogue's E01, and the overlap of the two
        # seasons' numbers is how the household says so.
        straight_households = {
            t for t in placements if household_numbers_straight(
                placements[t], getattr(self, "_folders_by_file", {}))}
        by_number: dict = {}
        for (parent, season, episode) in wanted:
            if (parent, season, episode) in found or parent not in straight_households:
                continue
            eps = (episodes_of or {}).get(parent) or set()
            hits = [s for (s, e) in eps if e == episode]
            if len(hits) == 1:
                by_number[(parent, season, episode)] = (parent, hits[0], episode)
        if by_number:
            more = match_write.episode_tconst_lookup(
                self.layout.online_db, sorted(set(by_number.values())),
                report=self.em.log)
            for key, alt in by_number.items():
                if alt in more:
                    found[key] = more[alt]
        # Counted out loud either way.  "0 of 412 resolved" is a fact about the
        # catalogue worth seeing; silence here was how a library-wide loss of
        # every episode id looked exactly like a successful run.
        self.em.log("episode ids: %d of %d resolved%s." % (
            len(found), len(wanted),
            " (%d by number alone)" % len(by_number) if by_number else ""))
        if not found:
            return
        for tconst, files in placements.items():
            for f in files:
                key = (tconst, f.get("season_number"), f.get("episode_number"))
                if key in found:
                    f["episode_tconst"], f["episode_title"] = found[key]

    # ---------------------------------------------------------------- driver
    def run(self) -> int:
        self.cancel.watch_stdin()
        stages = (protocol.STAGES if self.args.stage == "all"
                  else (self.args.stage,))
        self.em.state(JobState.RUNNING, stages=list(stages),
                      labels=protocol.STAGE_LABELS)

        result: dict = {}
        try:
            for stage in stages:
                self.em.log(protocol.STAGE_LABELS[stage])
                self.preflight(stage)
                if stage == protocol.STAGE_SCAN:
                    result = self.stage_scan()
                elif stage == protocol.STAGE_PROBE:
                    result = self.stage_probe()
                else:
                    result = self.stage_match()
        except Cancelled:
            self.em.state(JobState.CANCELLED)
            self.em.done(False, cancelled=True)
            return EXIT_CANCELLED
        except Unavailable as exc:
            # Not a failure: a precondition is missing and the message says
            # what to do about it.  The readout shows this instead of pointing
            # at a log file the user has no reason to open.
            self.em.error(str(exc), fatal=True)
            self.em.state(JobState.FAILED)
            self.em.done(False, unavailable=True, reason=str(exc))
            return EXIT_UNAVAILABLE
        except Exception as exc:                     # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            self.em.error(f"{type(exc).__name__}: {exc}")
            self.em.state(JobState.FAILED)
            self.em.done(False)
            return EXIT_FAILED

        self.em.state(JobState.FINISHED)
        # Counts are prefixed rather than splatted bare: Probe's status counts
        # include a key called "ok", which would collide with done()'s own
        # first argument and raise instead of reporting a successful run.
        self.em.done(True, stage=stages[-1], **{
            f"n_{k}": v for k, v in result.items()
            if isinstance(v, (int, float, str))})
        return EXIT_OK


# --------------------------------------------------------------- config-only

def _config_commands(args, layout: paths.Layout) -> int | None:
    """``--add-root`` and friends.  Return an exit code, or None to carry on.

    These live in the worker rather than in a separate script so that the
    folder list can be managed before any window exists -- which is how the
    pipeline gets exercised long before Window 5 is built.
    """
    cfg = config_mod.load(layout.config)

    if args.list_roots:
        if not cfg.roots:
            print("no roots configured")
        for r in cfg.roots:
            marker = "ok" if r.resolved().is_dir() else "UNREACHABLE"
            print(f"{r.root_id}\t{marker}\t{r.root_path}")
        return EXIT_OK

    if args.add_root:
        try:
            root = cfg.add_root(args.add_root)
        except config_mod.ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_UNAVAILABLE
        config_mod.save(cfg, layout.config)
        print(f"added {root.root_id}: {root.root_path}")
        return EXIT_OK

    if args.remove_root:
        if not cfg.remove_root(args.remove_root):
            print(f"error: no root {args.remove_root}", file=sys.stderr)
            return EXIT_UNAVAILABLE
        config_mod.save(cfg, layout.config)
        print(f"removed {args.remove_root}")
        return EXIT_OK

    if args.repoint_root:
        root_id, _, new_path = args.repoint_root.partition("=")
        try:
            root = cfg.repoint_root(root_id.strip(), new_path.strip())
        except config_mod.ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_UNAVAILABLE
        config_mod.save(cfg, layout.config)
        print(f"{root.root_id} now points at {root.root_path}")
        return EXIT_OK

    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="app.local_data.worker")
    ap.add_argument("--stage", choices=(*protocol.STAGES, "all"),
                    help="which stage to run")
    ap.add_argument("--data-dir", default=None,
                    help="override the data folder (testing)")
    ap.add_argument("--jobs", type=int, default=0,
                    help="ffprobe workers (probe only)")
    ap.add_argument("--force", action="store_true",
                    help="re-probe everything, ignoring probe_signature")
    ap.add_argument("--add-root", metavar="PATH")
    ap.add_argument("--remove-root", metavar="ROOT_ID")
    ap.add_argument("--repoint-root", metavar="ROOT_ID=PATH",
                    help="move a root without losing its probe data or matches")
    ap.add_argument("--list-roots", action="store_true")
    args = ap.parse_args(argv)

    layout = paths.Layout(args.data_dir)
    layout.ensure()

    code = _config_commands(args, layout)
    if code is not None:
        return code

    if not args.stage:
        ap.error("--stage is required unless a config command is given")

    protocol.configure_stdio()
    return Run(args).run()


if __name__ == "__main__":
    sys.exit(main())
