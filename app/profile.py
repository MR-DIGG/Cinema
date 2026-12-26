"""The user profile — the accounts, and everything hung off one.

``LAYOUT.md`` §10.1 and §10.3.  This is build-order item 1: the Top 4 picker,
Swap Acc and every rail on the home page read out of here, so nothing else in
Part II can be finished until it exists.

**One JSON file for every account, not one per account.**  ``profiles.json``
lives beside ``config.json`` in ``%LOCALAPPDATA%\\Cinéma\\`` and is written the
same way — a temp file in the same folder, then ``os.replace`` — for the same
reason ``local_data/config.py`` gives: this and the root list are the only two
files in the data folder that **cannot be rebuilt from anything else**, so a
crash mid-save must leave the previous file rather than half of the new one.
It is one file rather than one per account because the Swap Account screen has
to *enumerate* accounts, and a directory listing is a second, weaker source of
truth for a set that also has to record which member is live.

**Why not ``QSettings``.**  ``main.py`` already calls ``setOrganizationName``
and ``setApplicationName``, so it would have been free — but on Windows it
writes to the registry, which is outside the data folder, invisible to ``Open
Data Folder.cmd``, and awkward for ordered lists.  §10.3 wanted the profile to
sit with the files it is backed up alongside.  **Why not SQLite**: the three
media stores are databases because ``ATTACH`` makes their joins free; nothing
here is ever joined to anything, and a database is the one shape a user cannot
open and fix by hand.

**The account number is a surrogate and the name is separate.**  ``account_id``
is allocated the way ``root_id`` is in ``local_data/config.py`` — sequential,
never derived from anything about the account — because every collection below
hangs off it.  Renaming is therefore free and can never orphan a watchlist.
The name is what Account Settings edits; the number is what the data points at.

**One ``profile_changed`` signal, not one per collection.**  §11.3 is the
reason: Swap Acc replaces *every* collection at once, so a per-field signal set
would have to be emitted five times in a row on a swap and every listener would
need all five connections anyway.  One signal, emitted after any write, means a
rename costs a listener the same repaint a swap does — which is more work than
a rename strictly needs, and far less than the class of bug where a screen
misses the one signal it forgot to connect.

**The constructor does no IO.**  ``load()`` is separate so that
``BootController`` can build this object on the **GUI thread** — giving it the
right thread affinity for its signal — and then have ``BootWorker`` fill it on
the boot thread.  A ``QObject`` constructed on a worker thread that is then
destroyed has queued connections that silently never deliver, which looks
exactly like a UI that ignores the user.

**Writes are synchronous, and they are the last thing a mutation does.**  §11.6
settled the first half: Close App confirms through a panel, but a crash never
reaches that panel, so the file has to be correct after every edit rather than
at shutdown.  The second half is the harder one — every mutator below takes an
undo snapshot first and **puts the object back if the write fails**.  Without
that, a rename on a full disk leaves the new name on screen, the old one on
disk, and nothing to tell the user which they have; the screen would be showing
a state that does not exist.

**Only a file that is not there is a first run.**  A file that exists and
yields no readable account is damage, not emptiness, and the profile refuses to
run rather than inventing an account over the top of it.  That distinction is
the whole reason the atomic write is worth having: it would be pointless to
protect the bytes against a crash and then overwrite them at the next start
because a hand edit turned ``accounts`` into an object.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

# The folder rule ships in three places already (``Open Data Folder.cmd`` and
# both packages' ``paths.py``) and each copy is a maintenance cost §10.3
# records.  This imports one of them rather than adding a fourth: ``paths.py``
# imports nothing but ``os``/``sys``/``pathlib``, so boot pays nothing for it,
# and §10.3 names the catalogue's copy as the resolver.  The dependency runs
# app → package, which is the direction that is already allowed; the rule the
# packages must honour is the other one, and this does not touch it.
from .online_data.paths import data_dir

PROFILE_VERSION = 1

#: Ranks 1–4.  The list is always this long; an empty slot is ``None`` rather
#: than a short list, so a slot's rank never depends on how many are filled.
TOP_4_SLOTS = 4

#: How many titles ``recently_watched`` keeps.  The home rail shows seven and
#: pages five at a time, so fifty is many screens deep — and the point of a cap
#: is that the one irreplaceable file in the data folder cannot grow without
#: bound just because somebody kept watching things.
RECENTLY_WATCHED_CAP = 50

#: ``001``, ``002``, ``003``…  Three digits because that is what §10.1 wrote and
#: what the Account screen is set to display; a fourth account-hundred would
#: simply be four digits rather than an error.
ACCOUNT_NUMBER_WIDTH = 3

#: Longest name Account Settings will store.  The field scrolls rather than the
#: window growing — ``SETTINGS_W`` is 520 and the name is set at ``T_DISPLAY``,
#: so about two dozen characters is what fits at rest.
ACCOUNT_NAME_MAX = 24

#: The two stream choices §18.13 remembers per title.  The spelling is the
#: player's own (``PlayerPage._tracks(which)``), and anything else at the door
#: is refused rather than stored under a third key nobody reads.
TRACK_KINDS = ("audio", "subtitle")


def profiles_json(create_parent: bool = False) -> Path:
    """The one file.  Beside ``config.json``, and for the same reasons.

    ``create_parent`` defaults to **False**, unlike the two packages' path
    helpers: merely asking a profile where its file would be must not create
    ``%LOCALAPPDATA%\\Cinéma``.  ``_write`` makes the folder when it needs it.
    """
    return data_dir(create=create_parent) / "profiles.json"


# ==================================================================== the item

def _finite_or_none(raw):
    """A real number, or ``None`` for anything that is not one.

    ``json`` accepts bare ``Infinity`` and ``NaN`` literals, and the file is
    hand-editable on purpose, so both will happen.  ``OverflowError`` is in the
    list for the same reason ``wash_index``'s conversion has it.
    """
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


@dataclass
class MediaRef:
    """What all four collections hold — one class, so a tile renders the same
    wherever it appears (§10.1).

    ``wash_index`` is the artwork.  The project has no image assets at all: §6
    generates every thumbnail from one integer, and item *n* always resolves to
    the same picture, which is what makes a title recognisable across two
    rails.  Storing the index rather than a path is what keeps that true after
    the catalogue is rebuilt.

    ``media_path`` is dataset B's file when the title is owned and empty when it
    is not — a profile may perfectly well hold a title the user has no copy of,
    which is exactly what a watchlist is for.
    """

    media_id: str
    media_title: str = ""
    wash_index: int = 0
    media_path: str = ""
    #: Where in the title the user asked for a still — seconds — or ``None``.
    #: Written by the Top 4 slot menu's *Add screenshot* (§11.2) and read by
    #: nothing yet: the screenshot itself is deferred, and this is the one
    #: fact it cannot rediscover.  ``still_at_s`` and not ``screenshot_s``,
    #: because §9.7 already calls the picture a *still* and the unit rule in
    #: ``local_data/schema.py`` puts the unit in the name.
    still_at_s: float | None = None
    #: **How the still is framed inside the shape that shows it** (§10.1).  All
    #: three are in SOURCE-IMAGE FRACTIONS, never pixels: the same ref is drawn
    #: in Home's 176 x 170 triangle, the picker's 96 x 92 one and Window 7's
    #: 352 x 340 one, and a stored pixel offset would mean three different
    #: pictures.  ``still_focus_x`` / ``_y`` name the point of the source that
    #: lands on the shape's centre; ``still_zoom`` is a multiple of COVER FIT,
    #: so 1.0 fills the shape's box exactly and below 1 leaves black around it.
    #:
    #: No ``_frac`` suffix, against ``schema.py``'s unit rule, because a
    #: fraction has no unit to name — the rule is there so ``duration`` cannot
    #: be read as minutes when it is seconds, and there is no rival reading of
    #: a number documented as 0..1.  Recorded so the exception is a decision.
    #:
    #: Absent on every ref that has no still, and RESET whenever ``still_at_s``
    #: changes: a new timestamp is a different shot, and a framing carried over
    #: from the old one is aimed at something that is no longer there.
    still_focus_x: float | None = None
    still_focus_y: float | None = None
    still_zoom: float | None = None

    def to_json(self) -> dict[str, Any]:
        out = {
            "media_id": self.media_id,
            "media_title": self.media_title,
            "wash_index": self.wash_index,
            "media_path": self.media_path,
        }
        # Absent rather than ``null``, so every ref written before the field
        # existed round-trips byte-for-byte and a hand reader sees it only
        # where it means something.
        if self.still_at_s is not None:
            out["still_at_s"] = self.still_at_s
        for key in ("still_focus_x", "still_focus_y", "still_zoom"):
            value = getattr(self, key)
            if value is not None:
                out[key] = value
        return out

    def still_frame(self) -> tuple:
        """``(focus_x, focus_y, zoom)`` with the defaults filled in.

        The defaults live here and not at the field, because *absent* has to
        stay distinguishable from *centred at cover fit* on the way to and from
        the file — that is what keeps a ref written before §10.1 gained them round-tripping
        byte for byte — while every reader wants three numbers.
        """
        return (0.5 if self.still_focus_x is None else float(self.still_focus_x),
                0.5 if self.still_focus_y is None else float(self.still_focus_y),
                1.0 if self.still_zoom is None else float(self.still_zoom))

    @classmethod
    def from_json(cls, raw: Any) -> "MediaRef | None":
        """A row that cannot be read is dropped, never guessed at.

        The file is hand-editable on purpose, so half a row is a thing that
        will happen; a dropped tile is recoverable and a fabricated one is not.
        """
        if not isinstance(raw, dict) or not raw.get("media_id"):
            return None
        # OverflowError is in the list because ``json`` accepts a bare
        # ``Infinity`` literal and ``int(inf)`` raises it -- a class of error
        # ValueError does not cover.
        try:
            wash = int(raw.get("wash_index", 0))
        except (TypeError, ValueError, OverflowError):
            wash = 0
        still = raw.get("still_at_s")
        if still is not None:
            try:
                still = float(still)
            except (TypeError, ValueError, OverflowError):
                still = None
            # A negative or non-finite time names no frame; dropped, not
            # clamped, for the same reason a half row is dropped above.
            if still is not None and not (math.isfinite(still) and still >= 0):
                still = None
        # The framing rides on the still: three numbers describing where to aim
        # a picture that is not there describe nothing, and keeping them would
        # let a stale framing reappear when a still is cut again.
        focus_x = focus_y = zoom = None
        if still is not None:
            focus_x = _finite_or_none(raw.get("still_focus_x"))
            focus_y = _finite_or_none(raw.get("still_focus_y"))
            zoom = _finite_or_none(raw.get("still_zoom"))
            # A zoom of zero or less is not a framing, it is a division by zero
            # waiting in ``cover_scale``.  Dropped, not clamped — the same
            # posture as a half row.
            if zoom is not None and zoom <= 0:
                zoom = None
        return cls(
            media_id=str(raw["media_id"]),
            media_title=str(raw.get("media_title") or ""),
            wash_index=wash,
            media_path=str(raw.get("media_path") or ""),
            still_at_s=still,
            still_focus_x=focus_x,
            still_focus_y=focus_y,
            still_zoom=zoom,
        )


# ================================================================= one account

@dataclass
class Account:
    """One user's whole world.  ``account_id`` is the key; everything else moves.

    ``recently_watched`` and ``watchlist`` are two ordered lists of the same
    type, which is precisely why they are not called ``watch_history`` and
    ``watchlist``: those two differ by four characters in the middle of a word,
    and the day somebody writes the wrong one the bug is a silent no-op.  The
    home page's own rail head already says "Recently watched", so this is the
    name that was already on screen.
    """

    account_id: str
    account_name: str = ""
    top_4: list = field(default_factory=lambda: [None] * TOP_4_SLOTS)
    recently_watched: list = field(default_factory=list)
    watchlist: list = field(default_factory=list)
    #: ``media_id`` → ``{"position_s": seconds, "file_id": int}`` — where in
    #: the title playback left off, and in **which file** (§18.9).  A dict and
    #: not a list because there is exactly one position per title and the
    #: lookup is by id.  ``file_id`` is absent, not null, when unknown — the
    #: same rule ``MediaRef.still_at_s`` follows — and names the episode for a
    #: series or the exact copy for a film with two encodes.  Entries written
    #: before playback existed were bare seconds; ``from_json`` upgrades them
    #: on read, so every in-memory entry has one shape.
    resume: dict = field(default_factory=dict)
    #: §9.13's deck.  ``pool name`` → ``[rail_key, …]``, oldest dealt first —
    #: the keys this account has already been shown, per rotating row.
    #:
    #: **This is the whole of the deck's memory, and it lives here because
    #: nowhere else wanted it.**  §13 put the question as: "where the deck's
    #: ring of dealt keys lives — ``profiles.json`` costs a migration and no
    #: other file wants it".  Ian settled it 2026-08-25: here, weekly.  The
    #: migration is one ``dict.get`` in ``from_json``, because a file written
    #: before this field existed simply has no key and reads as an empty deck —
    #: which is also the correct starting state, so the upgrade path and the
    #: first-run path are the same path and only one of them can rot.
    #:
    #: Per **account**, not per app, for the reason Swap Acc exists at all: two
    #: people in one household should not be dealt each other's weeks.  A
    #: second profile therefore starts its own deck, and that is intended.
    #:
    #: ``seen`` is a **list and not a set** because it is written to JSON and
    #: read back, and a stable order is what makes two runs over one file
    #: produce the same deck.  An exhausted deck is cleared outright rather
    #: than trimmed from the front — ``RailPool.deal`` reshuffles when every
    #: card is gone, and there is nothing to age out before then.
    #:
    #: The key is a **pool AND the world it was dealt for** — see
    #: ``rail_pool.pool_key``.  One key per pool name was a real defect: the
    #: library page and a genre page ask the same pool for a card out of
    #: different candidate lists, so each visit rewrote the other's row.
    #:
    #: The stored shape is ``{key: {"week", "key", "seen"}}`` — this week's
    #: card kept beside the ring, because **the deal has to be stable within a
    #: week**.  Every control change on Explore rebuilds every rail, so a deck
    #: that remembered only what it had dealt would advance on each rebuild and
    #: hand out a new director every time a filter moved.
    rail_decks: dict = field(default_factory=dict)
    #: §18.13 — the audio and subtitle track this account last chose on a
    #: title, ``{media_id: {"audio": {...}, "subtitle": {...}}}``, each inner
    #: dict ``{"track_id": int, "track_name": str}``.  Keyed by **title**, not
    #: file, because the whole point is that the choice made on episode 3
    #: holds for episode 4 — and across app runs, which is why it is here and
    #: not in the page.  Both the id and the name are kept: ids are what
    #: libVLC takes, names are what survive a different encode of the next
    #: episode, and the player matches by name first (see
    #: ``PlayerPage._apply_track_choices``).  Per account for ``resume``'s
    #: reason — a second profile watching the same show in another language
    #: is the ordinary case, not the odd one.  A file written before this key
    #: existed has no key and reads as no choices, so the migration is a
    #: ``dict.get``.
    track_choices: dict = field(default_factory=dict)
    #: §9.7d — which version of a series this account watches, as
    #: ``{media_id: "uncropped|1080p|"}``.  Per title and per account for
    #: ``track_choices``' two reasons, and absent reads as no choice.
    version_choices: dict = field(default_factory=dict)

    def display_name(self) -> str:
        """What a LIST of accounts shows.  Never empty, so no row needs a
        fallback of its own.

        An unnamed account reads as ``Account 001`` — the same string the swap
        list showed before names existed, so naming nothing changes nothing.
        The Account Settings screen is the other way round and does *not* use
        this: there the number is already printed above the field, so the field
        says ``Unnamed`` instead of saying it twice.
        """
        return self.account_name or f"Account {self.account_id}"

    def to_json(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "account_name": self.account_name,
            "top_4": [None if r is None else r.to_json() for r in self.top_4],
            "recently_watched": [r.to_json() for r in self.recently_watched],
            "watchlist": [r.to_json() for r in self.watchlist],
            # Fresh inner dicts, not shared ones: this snapshot is also the
            # rollback copy ``_commit`` holds, and a shared inner dict would
            # let a later in-place edit rewrite history.  ``set_resume``
            # replaces entries wholesale today; this keeps that a convention
            # rather than a requirement.
            "resume": {media_id: dict(entry)
                       for media_id, entry in self.resume.items()},
            # Fresh inner lists, for the reason the resume dicts above are
            # fresh: this snapshot is also ``_commit``'s rollback copy, and a
            # shared list would let a later ``append`` rewrite history.
            "rail_decks": {pool: {"week": state.get("week", ""),
                                  "key": state.get("key", ""),
                                  "seen": list(state.get("seen") or ())}
                           for pool, state in self.rail_decks.items()},
            # Fresh inner dicts, for the same rollback reason as ``resume``.
            "track_choices": {
                media_id: {which: dict(choice)
                           for which, choice in per_title.items()}
                for media_id, per_title in self.track_choices.items()},
            "version_choices": dict(self.version_choices),
        }

    @classmethod
    def from_json(cls, raw: Any) -> "Account | None":
        if not isinstance(raw, dict) or not raw.get("account_id"):
            return None
        acc = cls(account_id=str(raw["account_id"]),
                  account_name=str(raw.get("account_name") or "")[:ACCOUNT_NAME_MAX])

        # Padded and truncated rather than trusted: a hand-edited file with
        # three slots would otherwise make rank 4 an IndexError at paint time.
        slots = raw.get("top_4")
        if not isinstance(slots, list):
            slots = []
        acc.top_4 = [MediaRef.from_json(s) for s in slots[:TOP_4_SLOTS]]
        acc.top_4 += [None] * (TOP_4_SLOTS - len(acc.top_4))

        acc.recently_watched = _refs(raw.get("recently_watched"))[:RECENTLY_WATCHED_CAP]
        acc.watchlist = _refs(raw.get("watchlist"))

        resume = raw.get("resume")
        if isinstance(resume, dict):
            for media_id, entry in resume.items():
                # Two spellings arrive — bare seconds from before playback
                # existed, and the ``{"position_s", "file_id"}`` dict §18.9
                # writes — and exactly one leaves.  Upgrading here rather than
                # in every reader is what lets ``resume_position`` stay three
                # lines.
                file_id = None
                if isinstance(entry, dict):
                    position = entry.get("position_s")
                    file_id = entry.get("file_id")
                else:
                    position = entry
                try:
                    seconds = float(position)
                except (TypeError, ValueError, OverflowError):
                    continue
                if not (math.isfinite(seconds) and seconds >= 0):
                    continue
                kept = {"position_s": seconds}
                if file_id is not None:
                    try:
                        kept["file_id"] = int(file_id)
                    except (TypeError, ValueError, OverflowError):
                        pass
                # Zero into no file is the absence ``set_resume`` refuses to
                # store; zero into a file is §18.15's "up to this episode".
                if seconds <= 0 and "file_id" not in kept:
                    continue
                acc.resume[str(media_id)] = kept

        # The migration, in full.  A file written before §9.13 has no key here
        # and reads as an empty deck, which is exactly what a new account gets
        # — so there is one path and not two.  Everything is coerced rather
        # than trusted, for ``top_4``'s reason: this file is hand-editable on
        # purpose and a stray number in the list would be a TypeError at deal
        # time, three screens away from the edit that caused it.
        decks = raw.get("rail_decks")
        if isinstance(decks, dict):
            for pool, state in decks.items():
                if not isinstance(state, dict):
                    continue
                seen = state.get("seen")
                acc.rail_decks[str(pool)] = {
                    "week": str(state.get("week") or ""),
                    "key": str(state.get("key") or ""),
                    "seen": ([str(k) for k in seen if k]
                             if isinstance(seen, list) else [])}

        # §18.13, coerced rather than trusted for the decks' reason.  A choice
        # missing its id is dropped — a name alone cannot be handed to libVLC
        # when no track by that name exists, and that is the only fallback.
        choices = raw.get("track_choices")
        if isinstance(choices, dict):
            for media_id, per_title in choices.items():
                if not isinstance(per_title, dict):
                    continue
                kept = {}
                for which in TRACK_KINDS:
                    choice = per_title.get(which)
                    if not isinstance(choice, dict):
                        continue
                    try:
                        track_id = int(choice.get("track_id"))
                    except (TypeError, ValueError, OverflowError):
                        continue
                    kept[which] = {"track_id": track_id,
                                   "track_name": str(choice.get("track_name")
                                                     or "")}
                if kept:
                    acc.track_choices[str(media_id)] = kept
        versions = raw.get("version_choices")
        if isinstance(versions, dict):
            acc.version_choices = {str(m): v for m, v in versions.items()
                                   if isinstance(v, str) and v}
        return acc


def _refs(raw: Any) -> list:
    if not isinstance(raw, list):
        return []
    return [r for r in (MediaRef.from_json(x) for x in raw) if r is not None]


# =================================================================== the object

class UserProfile(QObject):
    """The live account, the accounts beside it, and one signal.

    Reloadable **in place** rather than replaced, which §11.3 identified as the
    load-bearing decision: a binding made once at construction stays valid for
    the life of the app, so Swap Acc re-wires nothing.  Replacing the object on
    every swap would mean every window that ever held a reference has to be told
    about the new one, and the window that forgets keeps editing a dead account.
    """

    #: Something in the profile changed — a rename, a Top 4 pick, a whole swap.
    #: Listeners re-read whatever they display; see the module docstring for why
    #: there is one signal and not five.
    profile_changed = Signal()

    def __init__(self, path=None, parent=None):
        super().__init__(parent)
        # ``path`` is the same seam ``ManageDataWindow`` takes as ``data_dir``:
        # without it the smoke test would read and write the real profile of
        # whoever ran it, which is the one file in the program that nothing can
        # rebuild.
        self._path = Path(path) if path is not None else None
        self._accounts: list = []
        self._live_id = ""
        self._next_account_number = 1
        self._damaged = False

    # ------------------------------------------------------------------ paths
    def path(self) -> Path:
        """Resolved late, and without creating anything."""
        if self._path is None:
            self._path = profiles_json()
        return self._path

    # ------------------------------------------------------------------- load
    def load(self) -> None:
        """Read the file, creating the first account only if there is no file.

        **Every** failure below lands in the same place: the profile is marked
        damaged, holds no account, and refuses every write.  That includes a
        parse error, a folder that cannot be read or written, and — the case
        that matters most — a file that reads perfectly well and yields no
        account, which means a hand edit this parser did not understand.  The
        one thing this must never do is decide such a file is a first run and
        write an empty account over it.
        """
        self._damaged = False
        self._accounts = []
        self._live_id = ""
        self._next_account_number = 1
        try:
            self._read()
        except Exception:
            # Deliberately every exception and not a list of them: the input is
            # a file a human may have edited, so the set of ways it can fail is
            # not knowable from here, and every one of them has the same right
            # answer -- leave the file alone.
            self._damaged = True
            self._accounts = []
            self._live_id = ""

    def _read(self) -> None:
        """The body of ``load``.  Raises rather than returning a verdict."""
        try:
            # utf-8-SIG, not utf-8: Notepad writes a BOM on "Save as UTF-8",
            # and this file is hand-editable on purpose.  Opening it, changing
            # nothing and saving must not brick the profile.
            text = self.path().read_text("utf-8-sig")
        except FileNotFoundError:
            # The only first run there is.
            self._accounts = [Account(account_id=self._take_account_id())]
            self._live_id = self._accounts[0].account_id
            self._write()
            return

        raw = json.loads(text)
        if not isinstance(raw, dict):
            raise ValueError("profiles.json is not a JSON object")
        self._apply(raw)
        if not self._accounts:
            raise ValueError("profiles.json holds no readable account")

    def _apply(self, raw: dict) -> None:
        """Take a whole state from a ``to_json`` shape.

        Used by ``_read`` for the file and by ``_commit`` to roll a failed write
        back, which is why it *assigns* every field rather than adding to what
        is already there.
        """
        try:
            self._next_account_number = max(1, int(raw.get("next_account_number", 1)))
        except (TypeError, ValueError, OverflowError):
            self._next_account_number = 1

        rows = raw.get("accounts")
        if not isinstance(rows, list):
            # An id-keyed object here is a natural hand edit, and iterating one
            # yields its keys -- every account would parse to None and the file
            # would look empty.  Refusing it outright is what stops that being
            # mistaken for a first run.
            raise ValueError("profiles.json: 'accounts' is not a list")
        self._accounts = [a for a in (Account.from_json(x) for x in rows)
                          if a is not None]

        # A hand-edited file that added an account without bumping the counter
        # must not hand out a number that is already in use — the same guard
        # ``config.py`` puts on ``next_root_number``, and for the same reason.
        used = {a.account_id for a in self._accounts}
        while self._format_id(self._next_account_number) in used:
            self._next_account_number += 1

        self._live_id = str(raw.get("live_account_id") or "")
        if self._live_id not in used:
            self._live_id = self._accounts[0].account_id if self._accounts else ""

    def is_damaged(self) -> bool:
        """True when the file on disk could not be understood and was left alone."""
        return self._damaged

    def _writable(self) -> bool:
        """A profile whose file could not be read refuses **every** write.

        Not merely "does not save": the mutation is refused outright.  A user
        looking at an empty account list could otherwise make a new one, watch
        it appear, and lose it at the next start — and the file it would have to
        be written into is the very one being protected.

        Nothing on screen says so yet.  §2 has no error role, which is recorded
        as open against the Manage Data readout too; a settings window that can
        say "your profile could not be read" needs that role first.
        """
        return not self._damaged

    # ------------------------------------------------------------------- save
    def _write(self) -> None:
        """Atomic write.  Same folder as the target, or ``os.replace`` is not
        atomic — a temp directory is easily on another volume.

        ``allow_nan=False`` because ``NaN`` and ``Infinity`` are Python's own
        extensions to JSON: writing one would produce a file this program can
        read back and no other tool can, in a file advertised as openable.
        """
        target = self.path()
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(target.parent),
                                   prefix=".profiles-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(self.to_json(), fh, indent=2, ensure_ascii=False,
                          allow_nan=False)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _commit(self, undo: dict) -> bool:
        """Persist, then announce — and undo the whole edit if the write fails.

        ``undo`` is the ``to_json`` shape captured *before* the caller mutated
        anything.  A full disk, a read-only volume or a file another process is
        holding open must not be able to leave the object ahead of its file: the
        screens read this object, so a divergence is a screen showing a state
        that does not exist, and the user would find out at the next start.

        Persisting before emitting, in that order, because a listener may read
        the file — the Manage Data window is a separate window over the same
        folder — and it must not be able to see a state the disk does not.
        """
        try:
            self._write()
        except Exception:
            self._apply(undo)
            return False
        self.profile_changed.emit()
        return True

    def to_json(self) -> dict[str, Any]:
        # ``version`` is written and never read.  It is the hook a future shape
        # change needs and cannot add retroactively — a file with no version
        # stamp is one that has to be guessed at.
        return {
            "version": PROFILE_VERSION,
            "next_account_number": self._next_account_number,
            "live_account_id": self._live_id,
            "accounts": [a.to_json() for a in self._accounts],
        }

    # --------------------------------------------------------------- accounts
    def _format_id(self, number: int) -> str:
        return str(number).zfill(ACCOUNT_NUMBER_WIDTH)

    def _take_account_id(self) -> str:
        account_id = self._format_id(self._next_account_number)
        self._next_account_number += 1
        return account_id

    def accounts(self) -> tuple:
        """Every account, in the order they were created."""
        return tuple(self._accounts)

    def account_ids(self) -> tuple:
        return tuple(a.account_id for a in self._accounts)

    def account_by_id(self, account_id: str):
        for a in self._accounts:
            if a.account_id == account_id:
                return a
        return None

    def live_account(self):
        """The account every collection below reads.  ``None`` before ``load``."""
        return self.account_by_id(self._live_id)

    def live_account_id(self) -> str:
        """The id of the live account.

        Named for what it answers rather than ``account_id()``: three things
        sit next to each other — this, ``account_ids()`` for all of them, and
        ``Account.account_id`` for one of them — and only this one is about
        *which account is current*.  It is the file's own key, too.
        """
        return self._live_id

    def account_name(self) -> str:
        """The live account's stored name — empty when never renamed."""
        acc = self.live_account()
        return acc.account_name if acc else ""

    def display_name(self) -> str:
        acc = self.live_account()
        return acc.display_name() if acc else ""

    def rename_account(self, account_id: str, account_name: str) -> bool:
        """Give an account a name.  The number does not move, and cannot.

        Takes the id explicitly rather than assuming the live one: the screen
        that calls this knows which account it is showing, and the day those two
        disagree — a swap whose write failed is one way — the caller's answer is
        the right one.

        Trimmed and capped here rather than in the widget: the widget is one
        caller and the file is the thing that has to stay sane.
        """
        acc = self.account_by_id(account_id)
        if acc is None or not self._writable():
            return False
        account_name = str(account_name).strip()[:ACCOUNT_NAME_MAX]
        if account_name == acc.account_name:
            return False
        undo = self.to_json()
        acc.account_name = account_name
        return self._commit(undo)

    def new_account(self, account_name: str = ""):
        """Allocate the next number and make it live.  ``None`` if refused.

        Making it live is not a convenience: the screen that creates an account
        is the screen for choosing one, and an account created but not entered
        would leave the user looking at a list where nothing changed.
        """
        if not self._writable():
            return None
        undo = self.to_json()
        acc = Account(account_id=self._take_account_id(),
                      account_name=str(account_name).strip()[:ACCOUNT_NAME_MAX])
        self._accounts.append(acc)
        self._live_id = acc.account_id
        if not self._commit(undo):
            # The rollback took the counter back with it, so the number this
            # would have used is still free.
            return None
        return acc

    def swap_to(self, account_id: str) -> bool:
        """Change which account is live.  Everything on screen is now stale."""
        if (account_id == self._live_id or not self._writable()
                or self.account_by_id(account_id) is None):
            return False
        undo = self.to_json()
        self._live_id = account_id
        return self._commit(undo)

    # ------------------------------------------------------------------ top 4
    def top_4(self) -> tuple:
        """Four entries, always.  ``None`` where the slot is empty."""
        acc = self.live_account()
        return tuple(acc.top_4) if acc else (None,) * TOP_4_SLOTS

    def set_top_4_slot(self, rank: int, ref) -> bool:
        """Put ``ref`` in ``rank`` (1–4), or clear the slot with ``None``.

        A title already sitting in another slot is **lifted out of it** rather
        than duplicated: the Top 4 is a ranking, and the same film at both 1 and
        3 is not a state the picker should be able to reach.
        """
        acc = self.live_account()
        if acc is None or not self._writable() or not 1 <= rank <= TOP_4_SLOTS:
            return False
        undo = self.to_json()
        if ref is not None:
            for i, held in enumerate(acc.top_4):
                if held is not None and held.media_id == ref.media_id:
                    acc.top_4[i] = None
        acc.top_4[rank - 1] = ref
        return self._commit(undo)

    def set_top_4(self, refs) -> bool:
        """Replace all four at once — what a picker's confirm writes."""
        acc = self.live_account()
        if acc is None or not self._writable():
            return False
        undo = self.to_json()
        slots = list(refs)[:TOP_4_SLOTS]
        slots += [None] * (TOP_4_SLOTS - len(slots))
        acc.top_4 = slots
        return self._commit(undo)

    def top_4_rank(self, media_id: str) -> int:
        """Which rank holds ``media_id`` **in the file**, or 0.

        ``Top4Screen.slot_rank_of`` answers the same question from the widget's
        own copy of the slots.  Two names, because the day the two disagree the
        caller has to have said which one it meant.
        """
        for i, held in enumerate(self.top_4()):
            if held is not None and held.media_id == media_id:
                return i + 1
        return 0

    def set_top_4_still(self, rank: int, still_at_s) -> bool:
        """Record where slot ``rank``'s still should be cut; ``None`` forgets it.

        Writes the *slot's* ref rather than searching by id, because the slot
        is what the user pressed the menu on.  A refused time — negative,
        non-finite, not a number — is refused at the door, the way
        ``set_resume`` refuses one, so the failure names the caller.
        """
        acc = self.live_account()
        if acc is None or not self._writable() or not 1 <= rank <= TOP_4_SLOTS:
            return False
        held = acc.top_4[rank - 1]
        if held is None:
            return False
        if still_at_s is not None:
            try:
                still_at_s = float(still_at_s)
            except (TypeError, ValueError, OverflowError):
                return False
            if not math.isfinite(still_at_s) or still_at_s < 0:
                return False
        # **Unchanged is still a write when the framing is not the default.**
        # Re-cutting the same moment is how a user says "start that framing
        # again", and returning early would leave the old aim on a new picture.
        framing = (held.still_focus_x, held.still_focus_y, held.still_zoom)
        if held.still_at_s == still_at_s and framing == (None, None, None):
            return False
        undo = self.to_json()
        # A NEW ref, not ``held.still_at_s = …``: the screens hold references
        # to the old one, and a rollback rebuilds the account from ``undo``
        # without emitting — so an in-place mutation would leave a widget's
        # copy saying 42 while the file says nothing.  This is the only write
        # in the profile that touches a ref rather than a list, so it is the
        # only one that could.
        #
        # The framing is cleared with the same stroke.  A new timestamp is a
        # different shot, and an aim carried over from the old one points at
        # something that is no longer in the picture — so the reset belongs
        # here, where the time changes, rather than in a window that might
        # forget to ask for it.
        acc.top_4[rank - 1] = replace(held, still_at_s=still_at_s,
                                      still_focus_x=None, still_focus_y=None,
                                      still_zoom=None)
        return self._commit(undo)

    def set_top_4_still_frame(self, rank: int, focus_x, focus_y, zoom) -> bool:
        """How slot ``rank``'s still is framed — Window 7's one write (§5).

        Separate from ``set_top_4_still`` and not a wider version of it,
        because the two mean opposite things about the framing: setting a time
        RESETS the aim, and this one is the aim.  Folding them into one call
        would make "keep the framing" and "clear it" the same argument list.

        A slot with no still refuses: three numbers describing where to aim a
        picture that does not exist describe nothing.

        **It refuses nonsense and clamps nothing.**  ``STILL_ZOOM_MIN`` and
        ``STILL_ZOOM_MAX`` are design tokens, and this file does not import
        ``theme`` — the clamp lives in ``stills.clamp_zoom``, which is called by
        Window 7 on the way in and again by ``target_rect_for`` on the way to
        the screen.  Putting a second copy of the range here would make a
        hand-edited ``profiles.json`` legal or illegal depending on which of two
        files was edited last.
        """
        acc = self.live_account()
        if acc is None or not self._writable() or not 1 <= rank <= TOP_4_SLOTS:
            return False
        held = acc.top_4[rank - 1]
        if held is None or held.still_at_s is None:
            return False
        try:
            fx, fy, z = float(focus_x), float(focus_y), float(zoom)
        except (TypeError, ValueError, OverflowError):
            return False
        if not (math.isfinite(fx) and math.isfinite(fy) and math.isfinite(z)):
            return False
        if z <= 0:
            return False
        if (held.still_focus_x, held.still_focus_y, held.still_zoom) == (fx, fy, z):
            return False
        undo = self.to_json()
        acc.top_4[rank - 1] = replace(held, still_focus_x=fx,
                                      still_focus_y=fy, still_zoom=z)
        return self._commit(undo)

    # ------------------------------------------------------- recently watched
    def recently_watched(self) -> tuple:
        """Most recent first."""
        acc = self.live_account()
        return tuple(acc.recently_watched) if acc else ()

    def record_watched(self, ref) -> bool:
        """Move a title to the front of the list, or add it there.

        Moved rather than appended, so a title watched twice appears once — a
        rail with the same film four times along it is a bug the user reads as
        one, whatever the log says.
        """
        acc = self.live_account()
        if acc is None or ref is None or not self._writable():
            return False
        undo = self.to_json()
        acc.recently_watched = [r for r in acc.recently_watched
                                if r.media_id != ref.media_id]
        acc.recently_watched.insert(0, ref)
        del acc.recently_watched[RECENTLY_WATCHED_CAP:]
        return self._commit(undo)

    # --------------------------------------------------------------- watchlist
    def watchlist(self) -> tuple:
        """Newest first — reversed at the read, since 2026-09-27.

        The file keeps append order: an entry's position in ``profiles.json``
        IS its add time, every account already on disk flips correctly with
        no migration, and ``remove_from_watchlist`` and the undo snapshot are
        untouched.  Every reader in the app comes through here (Home's rail,
        See All, ``ExplorePage.watchlist_ids``, the remote server), so this
        one line is the whole change — and it now reads the same way
        ``recently_watched`` does, which inserts at 0.
        """
        acc = self.live_account()
        return tuple(reversed(acc.watchlist)) if acc else ()

    def in_watchlist(self, media_id: str) -> bool:
        """What the tile's bookmark chip draws itself from (§8.5)."""
        return any(r.media_id == media_id for r in self.watchlist())

    def add_to_watchlist(self, ref) -> bool:
        acc = self.live_account()
        if (acc is None or ref is None or not self._writable()
                or self.in_watchlist(ref.media_id)):
            return False
        undo = self.to_json()
        acc.watchlist.append(ref)
        return self._commit(undo)

    def remove_from_watchlist(self, media_id: str) -> bool:
        acc = self.live_account()
        if acc is None or not self._writable():
            return False
        keep = [r for r in acc.watchlist if r.media_id != media_id]
        if len(keep) == len(acc.watchlist):
            return False
        undo = self.to_json()
        acc.watchlist = keep
        return self._commit(undo)

    # ------------------------------------------------------------------ resume
    def resume_position(self, media_id: str) -> float:
        """Seconds into ``media_id``, or 0.0 — what the resume hero reads."""
        acc = self.live_account()
        if acc is None:
            return 0.0
        entry = acc.resume.get(media_id)
        if not isinstance(entry, dict):
            return 0.0
        return float(entry.get("position_s", 0.0) or 0.0)

    def resume_file_id(self, media_id: str):
        """Which **file** the position is into, or ``None`` — §18.9.

        For a series this is the episode; for a film with two copies it is the
        copy that was actually playing, so Resume reopens the encode the user
        was watching rather than silently swapping to the most capable one.
        ``None`` is every entry written before playback existed, and the reader
        falls back to the title's own answer (main file, or lowest owned
        episode) rather than refusing.
        """
        acc = self.live_account()
        if acc is None:
            return None
        entry = acc.resume.get(media_id)
        if not isinstance(entry, dict):
            return None
        file_id = entry.get("file_id")
        try:
            return int(file_id) if file_id is not None else None
        except (TypeError, ValueError, OverflowError):
            return None

    def set_resume(self, media_id: str, position_s: float,
                   file_id=None) -> bool:
        """Written on pause and on stop, so it must stay cheap.

        A position at or below zero **clears** the entry rather than storing a
        zero: "watched none of it" and "has no resume point" are the same fact,
        and keeping both spellings would mean every reader has to test for two.
        A position that is not a finite number is refused at the door rather
        than at the write, so the failure names the caller and not the disk.

        ``file_id`` names the exact file the position is into (§18.9) and may
        be ``None`` — a caller that does not know is not refused, because a
        position without a file is still worth more than no position.  It is
        stored as its own key rather than a second dict, so the file stays
        hand-editable and a legacy bare-seconds entry upgrades on its next
        write instead of needing a migration pass.
        """
        acc = self.live_account()
        if acc is None or not self._writable():
            return False
        try:
            seconds = float(position_s)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(seconds):
            return False
        entry = {"position_s": max(0.0, seconds)}
        if file_id is not None:
            try:
                entry["file_id"] = int(file_id)
            except (TypeError, ValueError, OverflowError):
                pass
        # Zero seconds into NO file is "watched none of it", and that is the
        # absence.  Zero seconds into a NAMED file is a different fact — "you
        # are up to this episode" — and §18.15 writes exactly that when an
        # episode plays to its end, so the next Watch opens the one after it
        # rather than the first.  A film never takes this shape: its finish
        # clears.
        if seconds <= 0 and "file_id" not in entry:
            return self.clear_resume(media_id)
        if acc.resume.get(media_id) == entry:
            return False
        undo = self.to_json()
        acc.resume[media_id] = entry
        return self._commit(undo)

    def clear_resume(self, media_id: str) -> bool:
        acc = self.live_account()
        if acc is None or not self._writable() or media_id not in acc.resume:
            return False
        undo = self.to_json()
        del acc.resume[media_id]
        return self._commit(undo)

    # ------------------------------------------------ §18.13 track choices
    def track_choice(self, media_id: str, which: str):
        """``{"track_id": int, "track_name": str}`` this account last chose on
        ``media_id`` for ``which`` (``audio`` or ``subtitle``), or ``None``.
        A fresh dict, so a caller cannot edit the profile by accident."""
        acc = self.live_account()
        if acc is None or which not in TRACK_KINDS:
            return None
        per_title = acc.track_choices.get(str(media_id))
        if not isinstance(per_title, dict):
            return None
        choice = per_title.get(which)
        return dict(choice) if isinstance(choice, dict) else None

    def set_track_choice(self, media_id: str, which: str, track_id,
                         track_name: str = "") -> bool:
        """Written when the user picks a track in the player — by row or by
        the ``B``/``V`` cycle — and never by the player applying a choice it
        was handed, or every episode open would be a profile write.

        ``-1`` is stored like any other id: for subtitles it is *Off*, and
        "this person turned the subtitles off on this show" is exactly the
        kind of fact the feature exists to keep.  A choice equal to the one
        held is not a write, for ``set_resume``'s reason.
        """
        acc = self.live_account()
        if (acc is None or not self._writable() or not media_id
                or which not in TRACK_KINDS):
            return False
        try:
            choice = {"track_id": int(track_id),
                      "track_name": str(track_name or "")}
        except (TypeError, ValueError, OverflowError):
            return False
        held = acc.track_choices.get(str(media_id)) or {}
        if held.get(which) == choice:
            return False
        undo = self.to_json()
        acc.track_choices.setdefault(str(media_id), {})[which] = choice
        return self._commit(undo)

    def version_choice(self, media_id: str) -> str:
        acc = self.live_account()
        return acc.version_choices.get(str(media_id), "") if acc else ""

    def set_version_choice(self, media_id: str, version_key: str) -> bool:
        """The band's version bubble was pressed (§9.7d).

        **Persisted and NOT announced**, the one write here that is not.
        ``profile_changed`` rebuilds Home's rails and reopens the band on the
        episode you are up to — so announcing it would throw away the episode
        just picked, on the press that chose its version.  Nothing on any
        page draws this fact except the band that sent it.
        """
        acc = self.live_account()
        if (acc is None or not self._writable() or not media_id
                or not version_key
                or acc.version_choices.get(str(media_id)) == version_key):
            return False
        undo = self.to_json()
        acc.version_choices[str(media_id)] = str(version_key)
        try:
            self._write()
        except Exception:
            self._apply(undo)
            return False
        return True

    # -------------------------------------------------------- §9.13's decks
    def rail_deck(self, pool: str) -> dict:
        """This account's state for one rotating row.

        ``{"week": "2026-W35", "key": "director:nm0000229", "seen": [...]}``,
        or an empty dict.  ``seen`` is the ring — every key dealt since the
        deck was last reshuffled, oldest first.
        """
        acc = self.live_account()
        if acc is None:
            return {}
        stored = acc.rail_decks.get(str(pool))
        if not isinstance(stored, dict):
            return {}
        return {"week": str(stored.get("week") or ""),
                "key": str(stored.get("key") or ""),
                "seen": list(stored.get("seen") or ())}

    def set_rail_deck(self, pool: str, week: str, key: str, seen) -> bool:
        """Record this week's card and the ring behind it.

        **Called when this world's week turns**, and not on every rebuild:
        every control change on Explore rebuilds every rail, and a deck that
        advanced on each one would deal a new director every time a filter
        moved — the page reshuffling under the user, which is precisely the bug
        ``Library._rail_seed``'s once-per-*run* grain has and §9.13 replaces.
        ``pool`` therefore names the **world** as well as the row; moving
        between the library page and a genre page is a different world and does
        write, once each per week.

        **Writes, and therefore emits.**  ``profile_changed`` reaches both
        pages, and on Explore it is compared against ``live_account_id`` and
        repaints rather than rebuilds — so this cannot loop.
        """
        acc = self.live_account()
        if acc is None or not self._writable():
            return False
        undo = self.to_json()
        acc.rail_decks[str(pool)] = {
            "week": str(week), "key": str(key),
            "seen": [str(k) for k in seen]}
        return self._commit(undo)
