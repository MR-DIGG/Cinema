"""Stills — the backend that turns a video file and a moment into a picture.

**This module is a backend, and it is written to be called by more than one
screen.**  Three parts of the app want a frame out of a file, and none of them
should own the machinery: the Top 4 slot's chosen still (§11.2), the highlight
band's five-frame strip (§9.7), and whatever the poster maker becomes.  So the
knowledge lives here once — where ``ffmpeg`` is, where a cut frame is kept, how
a file's real picture rectangle is found, and how a still is framed inside a
shape that is not its own aspect.  Nothing here imports a widget, knows what a
Top 4 is, or writes a profile.

The public surface, and who uses it:

======================================  =====================================
``find_ffmpeg(data_dir)``               anything that shells out to ffmpeg
``FfmpegMissing``                       ``INSTALL_HINT`` is fit to show a user
``still_dir`` · ``still_path``          the Top 4's named moment
``strip_path`` · ``strip_json``         §9.7's ``1..5.jpg`` — the same folder
``picture_rect_cached`` · ``save_...``  the crop, shared by every cutter
``strip_recipe`` · ``read_/write_``     what a strip was cut with
``StillCutter``                         cut one frame, asynchronously
``StripCutter``                         §9.7's five, slot by slot
``StillView``                           a stored still plus how it is framed
``pixmap_for``                          a small ``QPixmap`` cache
``target_rect_for`` · ``paint_still``   draw one inside any polygon
======================================  =====================================

**The cache convention is §9.7's and is not re-invented here.**
``%LOCALAPPDATA%\\Cinéma\\stills\\{file_id}\\`` holds everything cut from one
file: the strip's ``1.jpg`` … ``5.jpg``, a named moment as ``at_{ms}.jpg``, and
``crop.json``.  Keyed by **``file_id``, never by ``tconst``** — two copies of a
film are two sets of frames — and invalidated by ``probe_signature``, the
``size_bytes:mtime_ns`` pair Probe already stamps, so a re-encode regenerates
and a move does not.  Delete the folder and the next open rebuilds it.

**Nothing in here deletes a still.**  That is deliberate, and it reverses this
feature's first design.  A profile-driven sweep — "delete every still no ref
names" — would be a second deletion authority racing ``probe_signature``, and
it would delete another account's frames the moment two accounts held the same
film.  This is a cache with an invalidation story; it does not need an owner.

**Extraction is not a fourth stage.**  §16.8 fixes the stage names at
``scan · probe · match``, and a still is none of them: a ``QProcess`` started
by a window, reporting to nobody, belonging with playback rather than with the
pipeline.  That is why this module sits beside ``wash.py`` and not inside
``local_data/``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import (QObject, QProcess, QRectF, Qt, QTimer, Signal)
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPixmap

from . import theme

# Suppresses the console window each subprocess would otherwise flash on
# Windows.  Zero elsewhere, so the flag can be passed unconditionally — the
# same constant ``probe.py`` keeps, for the same reason.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

INSTALL_HINT = (
    "ffmpeg was not found. It ships with FFmpeg (https://ffmpeg.org/download.html); "
    "put ffmpeg.exe on PATH, drop it in the Cinéma data folder's bin\\ subfolder, "
    "or set probe.ffprobe in config.json and keep ffmpeg.exe beside it. "
    "Installing VLC does not provide it."
)

#: Where ffmpeg is looked for last, after the sibling, the bundle and PATH.
#: The same three folders ``probe.py`` guesses at, with the name swapped: a
#: machine that has one of the pair in one of these has the other there too.
_WINDOWS_GUESSES = (
    r"C:\ffmpeg\bin\ffmpeg.exe",
    r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
    r"C:\ProgramData\chocolatey\bin\ffmpeg.exe",
)


# ============================================================== timestamps
#
# These two moved here from ``add_screenshot_window`` when this module was
# written, and the move is the point: a timestamp is a fact about a moment in a
# file, not about a window, and this cutter needs to print one in a failure
# sentence.  ``add_screenshot_window`` imports both, so §5's description of
# them still names the module a reader would look in, and there is exactly one
# definition of each.

_PART = re.compile(r"\d+(\.\d+)?")


def format_timestamp(seconds: float) -> str:
    """``3727.0`` → ``1:02:07``; ``95.0`` → ``1:35``.  Whole seconds, floored:
    a still is cut at a frame, and a limit shown as ``1:52:07.48`` invites a
    precision the probe does not have."""
    import math

    total = max(0, int(math.floor(float(seconds))))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return "%d:%02d:%02d" % (h, m, s)
    return "%d:%02d" % (m, s)


def parse_timestamp(text: str):
    """``h:mm:ss`` · ``m:ss`` · ``ss`` → seconds, or ``None``.

    Colon-separated parts, each a non-negative number; only the last may carry
    a fraction.  ``1:75`` is refused rather than read as ``2:15`` — a typo
    should fail, not silently move.  A bare number is seconds, which is what
    the probe stores and what a user pasting from elsewhere is likeliest to
    have.
    """
    parts = str(text or "").strip().split(":")
    if not parts or len(parts) > 3:
        return None
    # Digits only, before ``float`` sees them: ``float`` also takes ``1e3``,
    # ``1_000`` and ``+5``, none of which is a timestamp anyone typed on
    # purpose.
    if any(not _PART.fullmatch(p.strip()) for p in parts):
        return None
    values = [float(p.strip()) for p in parts]
    if any(v != int(v) for v in values[:-1]):
        return None
    if len(values) > 1 and any(v >= 60 for v in values[1:]):
        return None
    total = 0.0
    for v in values:
        total = total * 60 + v
    return total


class FfmpegMissing(RuntimeError):
    """ffmpeg could not be found.  Carries a sentence fit to show a user.

    Separate from ``probe.ProbeUnavailable`` although the two are the same
    shape: a library can be fully probed on a machine that has ``ffprobe`` and
    no ``ffmpeg``, and the sentence a user needs is not the same one.
    """


def _exe_name(stem: str) -> str:
    return stem + ".exe" if sys.platform == "win32" else stem


def find_ffmpeg(data_dir=None) -> str:
    """Locate ffmpeg, or raise ``FfmpegMissing`` with an explanation.

    **The sibling of a known ffprobe wins**, and that is the one rule this
    search adds to ``probe.find_ffprobe``'s.  The two binaries ship in one
    archive, so a user who pointed ``probe.ffprobe`` at a portable copy, or
    dropped one in the data folder's ``bin\\``, has already answered this
    question and must not be asked it twice.  After that the order is
    ``probe.py``'s exactly: the bundle, ``PATH``, then the three guesses.
    """
    data_dir = Path(data_dir) if data_dir is not None else _default_data_dir()

    sibling = _ffmpeg_beside_ffprobe(data_dir)
    if sibling:
        return sibling

    bundled = data_dir / "bin" / _exe_name("ffmpeg")
    if bundled.is_file():
        return str(bundled)

    found = shutil.which("ffmpeg")
    if found:
        return found

    if sys.platform == "win32":
        for guess in _WINDOWS_GUESSES:
            if os.path.isfile(guess):
                return guess

    raise FfmpegMissing(INSTALL_HINT)


def _ffmpeg_beside_ffprobe(data_dir: Path):
    """``ffmpeg`` in the folder ``probe.py`` would find ``ffprobe`` in, or None.

    Every failure here is silent on purpose: this is a hint, not the answer.
    If the pipeline's own search raises, or the config is unreadable, the
    caller still has three more places to look.
    """
    try:
        from .local_data import config as ld_config
        from .local_data.probe import find_ffprobe

        try:
            cfg = ld_config.load(data_dir / "config.json")
        except Exception:
            cfg = ld_config.Config()
        probe_exe = Path(find_ffprobe(cfg, data_dir))
    except Exception:
        return None
    candidate = probe_exe.parent / _exe_name("ffmpeg")
    return str(candidate) if candidate.is_file() else None


def _default_data_dir() -> Path:
    from .local_data.paths import data_dir

    return Path(data_dir(create=False))


# ================================================================ the cache

def stills_root(data_dir=None) -> Path:
    """``…\\Cinéma\\stills`` — beside the three databases, inside the folder
    ``Open Data Folder.cmd`` opens."""
    base = Path(data_dir) if data_dir is not None else _default_data_dir()
    return base / "stills"


def still_dir(file_id: int, data_dir=None) -> Path:
    """One folder per **file**, holding everything ever cut from it."""
    return stills_root(data_dir) / str(int(file_id))


def still_path(file_id: int, at_s: float, data_dir=None) -> Path:
    """A named moment: ``at_{milliseconds}.jpg``.

    Milliseconds and not seconds because the name has to be exact — two times
    a fifth of a second apart are two different frames and must not collide —
    and an integer because a filename with a ``.`` in the middle of a number
    reads as an extension.  The ``at_`` prefix is what keeps it clear of
    §9.7's ``1.jpg`` … ``5.jpg``, which are strip *slots* and not times.
    """
    return still_dir(file_id, data_dir) / ("at_%d.jpg" % round(float(at_s) * 1000.0))


def strip_path(file_id: int, slot: int, data_dir=None) -> Path:
    """§9.7's five: ``1.jpg`` … ``5.jpg``.

    It lives here so that the still strip inherits this folder, this key and
    this invalidation rather than inventing a second set.  Prefer
    ``StillSource.strip_at`` wherever a source is in hand: this form falls back
    to the process default data folder, which is wrong under ``--data-dir``.
    """
    return still_dir(file_id, data_dir) / ("%d.jpg" % int(slot))


def tile_path(file_id: int, at_s: float, data_dir=None) -> Path:
    """A tile picture: ``tile_{milliseconds}.jpg`` — §24.

    **Keyed by the moment and never by the strip slot it may have come from.**
    A slot is transient — the bin redraws its mark, and `_invalidate_if_stale`
    re-cuts all five when the recipe moves — so a picture named ``3.jpg`` would
    silently become a different frame.  The moment is what the record stores,
    so the moment is what names the file, and the two can never disagree.

    Three prefixes now share this folder and all three must be tellable apart
    in a directory listing: ``1..5.jpg`` are strip slots, ``at_*.jpg`` is a
    named moment cut at full width for the Top 4, and ``tile_*.jpg`` is the
    same moment cut small for a rail.
    """
    return still_dir(file_id, data_dir) / ("tile_%d.jpg"
                                           % round(float(at_s) * 1000.0))


def crop_json(file_id: int, data_dir=None) -> Path:
    return still_dir(file_id, data_dir) / "crop.json"


def strip_json(file_id: int, data_dir=None) -> Path:
    return still_dir(file_id, data_dir) / "strip.json"


# ============================================================== the recipe
#
# **Why this is not a field on ``crop.json``.**  The obvious place to stamp
# "what were these frames cut with" is beside the crop, which is already read
# before every cut — and it is the wrong file twice over.  ``crop.json``
# describes the *picture rectangle*, which is a fact about the film and is
# shared with the Top 4's cutter, whose settings are deliberately different;
# bumping it would re-detect a crop that had not changed.  And it would not
# work: invalidating the crop does not delete ``1.jpg``, so ``readable()``
# would still short-circuit and the stale frame would stay for ever.
#
# So the strip stamps its own recipe in its own file, and the thing that
# recipe governs — the five slots — is what a mismatch clears.


# **The file has two halves, and the split is what makes a bin possible.**
# Until 2026-08-25 it was one dict — settings AND marks together — compared
# whole, so any difference cleared all five slots.  §9.7's bin replaces ONE
# moment, and under the old shape that meant: re-cut the other four as a side
# effect, every time, and — because the new mark was never written down — the
# binned frame walked straight back on the next open.  With a random draw it
# was worse than stale: the marks would be re-drawn on every band open, so
# every open was five ffmpeg runs, for ever, with nothing failing.
#
#   rule                 → probe_signature · search · cut_w · quality
#                          a change here means every slot is wrong
#   strip_marks_live     → one mark per slot, compared SLOT BY SLOT
#   strip_marks_discarded → moments this file has been told not to show again
#
# **Two lists of marks in one file is exactly the case the naming rule was
# written for** (§16): neither may be called `marks`.


def strip_rule(probe_signature: str, search: int, cut_w: int,
               quality: int) -> dict:
    """What decides how EVERY frame of a strip looks — the invalidate-all half.

    ``probe_signature`` is in here as well as in ``crop.json`` on purpose: a
    re-encode changes the picture, and a strip must invalidate on that event
    whether or not the settings moved.
    """
    return {
        "probe_signature": str(probe_signature or ""),
        "search": int(search),
        "cut_w": int(cut_w),
        "quality": int(quality),
    }


def read_strip_book(path) -> dict:
    """The file, in its current shape, or an empty book.

    **An older one-dict file reads as "no marks stored"**, so it invalidates
    once, re-cuts once, and is written back in the new shape. That is the whole
    migration and it is worth naming rather than designing: nothing is lost
    that a second of ffmpeg does not replace.
    """
    path = Path(path)
    try:
        raw = json.loads(path.read_text("utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict) or "rule" not in raw:
        return {}
    live = raw.get("strip_marks_live")
    gone = raw.get("strip_marks_discarded")
    return {
        "rule": raw["rule"] if isinstance(raw["rule"], dict) else {},
        "strip_marks_live": [float(m) for m in live] if isinstance(live, list)
        else [],
        "strip_marks_discarded": [float(m) for m in gone]
        if isinstance(gone, list) else [],
    }


def write_strip_book(path, book: dict) -> None:
    """A failure here costs one re-cut next time, which is not worth an
    exception — ``write_picture_rect``'s reasoning exactly."""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(book), "utf-8")
    except Exception:
        pass


#: How far a replacement must land from every mark this file has already used,
#: live or discarded, **in seconds and not in a fraction of the runtime**.
#: 0.01 of a runtime is 60 s on a feature and 13 s on a 22-minute episode; the
#: question "is this visibly the same frame" has one answer in both.
#:
#: It is the only rule on an otherwise free draw.  Ian chose *random anywhere*
#: over a bounded band and over a fixed comb, knowing the strip stops being
#: chronological; this exists because without it the bin can hand back the
#: frame it just took, which makes the button look broken.
BIN_MIN_GAP_S = 20.0

#: How many draws before a replacement gives up and keeps what it has.  A film
#: whose whole window is already spoken for is a real state — bin the same slot
#: forty times and it happens — and looping for ever is not an answer.
BIN_MAX_DRAWS = 24


def draw_replacement_mark(duration_s: float, used, window, rng) -> float:
    """A new moment for one slot, or ``0.0`` if the window is used up.

    Uniform over ``window`` — Ian's call, 2026-08-25 — with the one guard
    ``BIN_MIN_GAP_S`` describes.  ``rng`` is passed in rather than reached for,
    which is what makes this testable: a random draw asserted by equality is a
    check that cannot fail, and the smoke test pins the source instead.
    """
    lo, hi = float(window[0]), float(window[1])
    duration_s = float(duration_s or 0.0)
    if duration_s <= 0 or hi <= lo:
        return 0.0
    gap = BIN_MIN_GAP_S / duration_s
    for _ in range(BIN_MAX_DRAWS):
        pick = rng.uniform(lo, hi)
        if all(abs(pick - float(u)) > gap for u in used):
            return round(pick, 4)
    return 0.0


# ============================================================== the crop

@dataclass(frozen=True)
class PictureRect:
    """A file's true picture rectangle, in source pixels.

    ``None`` for ``rect`` means *the whole frame is picture* — which is a real
    answer and not a missing one, so it is stored rather than left absent.
    """

    rect: tuple | None          # (x, y, w, h) or None for "no crop needed"
    probe_signature: str = ""

    def as_filter(self) -> str:
        """The ``crop=`` clause, or empty when nothing needs cropping."""
        if not self.rect:
            return ""
        x, y, w, h = self.rect
        return "crop=%d:%d:%d:%d" % (w, h, x, y)


def picture_rect_cached(file_id: int, probe_signature: str, data_dir=None):
    """The stored crop for a file id, in the default or given data folder."""
    return picture_rect_from(crop_json(file_id, data_dir), probe_signature)


def picture_rect_from(path, probe_signature: str):
    """The stored crop at ``path``, or ``None`` when it must be detected.

    A cache entry stamped with a different ``probe_signature`` is treated as
    absent: the file was re-encoded, and the old rectangle describes a picture
    that no longer exists.
    """
    path = Path(path)
    try:
        raw = json.loads(path.read_text("utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    if str(raw.get("probe_signature") or "") != str(probe_signature or ""):
        return None
    rect = raw.get("rect")
    if rect is None:
        return PictureRect(None, str(probe_signature or ""))
    try:
        x, y, w, h = (int(v) for v in rect)
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    return PictureRect((x, y, w, h), str(probe_signature or ""))


def save_picture_rect(file_id: int, found: PictureRect, data_dir=None) -> None:
    write_picture_rect(crop_json(file_id, data_dir), found)


def write_picture_rect(path, found: PictureRect) -> None:
    """Write ``crop.json``.  A failure here is not worth an exception: the
    detection simply runs again next time, which costs a second."""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "probe_signature": found.probe_signature,
            "rect": list(found.rect) if found.rect else None,
        }), "utf-8")
    except Exception:
        pass


_CROP_LINE = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")


def parse_cropdetect(text: str):
    """The **last** ``crop=`` in one run's output, or ``None``.

    Last and not first: ``cropdetect`` refines its answer as it sees frames,
    and the first line is what a single dark frame suggested.
    """
    found = _CROP_LINE.findall(text or "")
    if not found:
        return None
    w, h, x, y = (int(v) for v in found[-1])
    if w <= 0 or h <= 0:
        return None
    return (x, y, w, h)


def union_rects(rects):
    """The **union**, never the intersection — the rule this whole detection
    hangs on.

    A dark or fade-heavy sample detects a rectangle far smaller than the
    picture.  Intersecting the samples would take that answer and cut real
    picture off permanently; the union's worst case is a sliver of bar left on,
    which the user can crop by hand in Window 7.  Losing picture is not
    recoverable and leaving a sliver is.
    """
    rects = [r for r in rects if r]
    if not rects:
        return None
    left = min(r[0] for r in rects)
    top = min(r[1] for r in rects)
    right = max(r[0] + r[2] for r in rects)
    bottom = max(r[1] + r[3] for r in rects)
    return (left, top, right - left, bottom - top)


#: A detected rectangle smaller than this share of the frame is refused and the
#: whole frame used instead.  ``cropdetect`` on a night scene will happily
#: report a tenth of the picture; a crop that aggressive is always wrong, and
#: the failure mode of *not* cropping is a black bar, which is visible and
#: fixable, while the failure mode of over-cropping is picture that is gone.
CROP_MIN_AREA = 0.5

#: Within this many pixels of the full frame, there is nothing to crop.  Two or
#: three pixels of dark edge is compression, not a letterbox.
CROP_SLACK_PX = 6


def settle_crop(detected, source_w: int, source_h: int):
    """Turn raw ``cropdetect`` output into the rectangle to actually use.

    Returns ``None`` for "use the whole frame", which is also what an
    implausible detection resolves to.
    """
    if not detected or source_w <= 0 or source_h <= 0:
        return None
    x, y, w, h = detected
    if w <= 0 or h <= 0:
        return None
    # Clamp to the frame: cropdetect has been known to report a rectangle one
    # pixel wider than the input on odd dimensions.
    x = max(0, min(int(x), source_w - 1))
    y = max(0, min(int(y), source_h - 1))
    w = max(1, min(int(w), source_w - x))
    h = max(1, min(int(h), source_h - y))
    if (w * h) < CROP_MIN_AREA * source_w * source_h:
        return None
    if (source_w - w) <= CROP_SLACK_PX and (source_h - h) <= CROP_SLACK_PX:
        return None
    return (x, y, w, h)


# ============================================================== the cutter

#: Where in the running time the crop is sampled from.  §9.7 established
#: 15–75 % as the window whose frames are neither studio idents nor spoilers;
#: these three sit inside it, and the same reasoning applies twice over here —
#: titles and end credits are often matted differently from the film.
CROP_SAMPLES = (0.25, 0.45, 0.65)

#: Seconds of keyframes each sample looks at.
CROP_WINDOW_S = 4

#: Seconds before one ffmpeg run is abandoned.  A corrupt file must not hang a
#: window — ``probe.timeout_s``'s argument, at a window's patience rather than
#: a batch job's.
RUN_TIMEOUT_MS = 20000


@dataclass(frozen=True)
class StillSource:
    """Which file a still comes out of, and everything needed to cut one.

    **Handed out as one object because its parts must agree.**  The timestamp a
    field validates against and the file a cutter opens have to be the same
    copy — a title with two copies has two lengths, and a time that is legal
    for the longer one runs off the end of the shorter.  ``Library.still_source``
    answers all of it in one query so the two can never be looked up apart.
    """

    file_id: int
    path: str
    duration_s: float | None = None
    probe_signature: str = ""
    width: int = 0
    height: int = 0
    #: **Where this file's stills are kept**, resolved by whoever built this —
    #: which in practice is ``Library``, the one object that knows which data
    #: folder it was opened against.  Carried rather than recomputed because
    #: ``Library`` takes a ``data_dir`` seam (the smoke test hands it a
    #: temporary one) and every other caller would otherwise fall back to the
    #: process default and look in the real ``%LOCALAPPDATA%``.  Empty means
    #: "the default", which is what a hand-built source in a test gets.
    still_folder: str = ""

    def still_at(self, at_s: float) -> Path:
        """This copy's frame at ``at_s``.  The ONE derivation of that path for
        anyone holding a source, so a window and a cutter cannot disagree
        about which file they are talking about."""
        if self.still_folder:
            return (Path(self.still_folder)
                    / ("at_%d.jpg" % round(float(at_s) * 1000.0)))
        return still_path(self.file_id, at_s)

    def strip_at(self, slot: int) -> Path:
        """This copy's strip slot — ``1.jpg`` … ``5.jpg``.

        ``still_at``'s twin, and it exists for the same reason: the folder
        comes off the SOURCE, which ``Library`` resolved against the data
        folder it was opened with.  A widget reaching for ``strip_path()``
        instead would fall back to the process default and, in a smoke test
        pointed at a temporary folder, write into the real ``%LOCALAPPDATA%``.
        """
        if self.still_folder:
            return Path(self.still_folder) / ("%d.jpg" % int(slot))
        return strip_path(self.file_id, slot)

    def tile_at(self, at_s: float) -> Path:
        """This copy's tile picture at ``at_s`` — ``still_at``'s third twin,
        and it exists for the same reason: the folder comes off the SOURCE, so
        a smoke test pointed at a temporary data folder cannot write into the
        real ``%LOCALAPPDATA%``."""
        if self.still_folder:
            return (Path(self.still_folder)
                    / ("tile_%d.jpg" % round(float(at_s) * 1000.0)))
        return tile_path(self.file_id, at_s)

    def strip_json_at(self) -> Path:
        if self.still_folder:
            return Path(self.still_folder) / "strip.json"
        return strip_json(self.file_id)

    def cut_signature_json_at(self) -> Path:
        """Which cut of the film this folder's ``at_*.jpg`` came out of.

        Named for what it holds and not for who writes it, per §16: it is not
        ``crop.json`` (a rectangle), not ``strip.json`` (a recipe for five
        slots), and the three must stay tellable apart at a glance in a folder
        listing.
        """
        if self.still_folder:
            return Path(self.still_folder) / "cut_signature.json"
        return still_dir(self.file_id) / "cut_signature.json"


def invalidate_named_moments(source: StillSource) -> int:
    """Clear ``at_*.jpg`` when the file behind them has been re-encoded.

    Returns how many frames were dropped.

    **Targeted invalidation, not the sweep this module refuses to have.** The
    prohibition (see the module docstring) is on an authority that walks the
    cache deciding what nobody needs. This deletes exactly the frames of
    exactly the file it is about to cut from, in the same breath — the rule
    ``StripCutter._invalidate_if_stale`` already follows, and the one ``cut()``
    follows when it unlinks a JPEG that will not decode.

    **The stamp goes down first**, for the reason the strip's recipe does: a
    run that is cancelled part-way must leave its frames describable, or the
    next open finds no stamp, deletes everything and starts over — and a user
    who keeps closing the window would never accumulate a cache at all.

    **A folder with no stamp is ADOPTED, never cleared.** Every install that
    predates this function has frames and no ``cut_signature.json``, and there
    is no evidence any of them are stale — deleting them would make shipping
    this fix indistinguishable, from the user's side, from the bug it fixes.
    The stamp is written and the frames are kept; a re-encode *after* that is
    caught, which is the case that was silent before.

    A source with no ``probe_signature`` stamps an empty string and matches
    another empty string, so a library that has never been probed keeps its
    frames instead of re-cutting them on every open.
    """
    want = str(source.probe_signature or "")
    path = source.cut_signature_json_at()
    try:
        have = str(json.loads(path.read_text("utf-8")).get("probe_signature")
                   or "")
    except (OSError, ValueError, AttributeError):
        have = None            # no stamp, or one that will not parse

    if have == want:
        return 0

    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(json.dumps({"probe_signature": want}) + "\n",
                        encoding="utf-8")
    except OSError:
        # A stamp that will not write is not a reason to keep stale pictures,
        # so the clearing below still runs — it just happens again next time.
        pass

    if have is None:
        return 0               # adopted

    dropped = 0
    for frame in folder.glob("at_*.jpg"):
        forget_pixmap(str(frame))
        try:
            frame.unlink()
            dropped += 1
        except OSError:
            pass
    return dropped


class StillCutter(QObject):
    """Cut **one exact frame**, asynchronously, with ``QProcess``.

    Not a thread and not a child process.  ``local_data`` and ``online_data``
    run in child processes because they are multi-minute jobs with a progress
    protocol; this is one frame, and ``QProcess`` lives on the GUI thread,
    reports through a signal and is killed with one call.  It also sidesteps
    the ``QObject``-affinity rule §10.3 records — there is no second thread for
    an object to belong to.

    **It obeys the timestamp; it does not improve on it.**  §9.7's strip cuts
    with ``thumbnail=200`` — the best frame in a window — because a fixed mark
    lands on a fade often enough to matter when *the app* chose the mark.  Here
    the user chose it, and silently moving to a more photogenic neighbour would
    answer a question nobody asked.  Straight ``-frames:v 1``.

    Up to four processes run in sequence: three ``cropdetect`` samples when the
    file's picture rectangle is not already cached, then the cut itself.
    """

    #: The frame is on disk at this path.
    finished = Signal(str)
    #: One sentence, fit to show a user, in the place §2 has no error role for.
    failed = Signal(str)
    #: Whether the LAST ``failed`` was about the film — ffmpeg ran to the end
    #: and found nothing it could write — or about the moment: no ffmpeg, no
    #: stills folder, a process that would not start, or the watchdog on a
    #: drive that had spun down.  ``TilePictureQueue`` records only the first
    #: kind (§24.5).  Until 2026-09-05 every ``failed`` was recorded as
    #: ``no_frame``, and one launch with ffmpeg off ``PATH`` — or one browse
    #: with the film drive asleep — marked every title it dealt as
    #: unphotographable until its file was re-encoded.
    last_failure_was_film = False
    #: Something is happening — the status line's cue to stop showing a range.
    started = Signal()

    def __init__(self, parent=None, data_dir=None):
        super().__init__(parent)
        # Only for ``find_ffmpeg`` and ``crop.json``; the frame's own path comes
        # off the source, which carries the folder the library resolved.
        self._data_dir = data_dir
        self._proc = None
        self._timeout = None
        self._exe = ""
        self._source = None
        self._at_s = 0.0
        self._out = ""
        self._pending = []          # crop samples still to run
        self._detected = []
        self._crop = None
        self._stage = ""            # "crop" | "cut" | ""
        # Per-call cut settings.  **Placeholders only** — ``cut()`` sets all
        # three before anything can reach ``_start_cut``, which is the only
        # reader, so these values are never the ones used.  They exist so the
        # attributes are declared in one place; do not read them as the
        # defaults, which live on ``cut()``'s signature where a caller sees
        # them.
        self._max_w = theme.STILL_MAX_W
        self._quality = 2
        self._search = 0

    # ------------------------------------------------------------- lifecycle
    def set_data_dir(self, data_dir) -> None:
        """Where to look for ffmpeg.  Handed down from ``Library.data_dir()``
        so the ``--data-dir`` seam reaches this too — a portable ffmpeg in a
        sandbox's ``bin\\`` must be found by the cutter and not only by Probe."""
        self._data_dir = data_dir

    def is_running(self) -> bool:
        return self._stage != ""

    def cut(self, source: StillSource, at_s: float, out=None, *,
            max_w: int = None, quality: int = 2, search: int = 0) -> None:
        """Start.  Any run already going is abandoned first.

        A cached frame is reported immediately and no process starts — which is
        what makes re-typing a time you have already seen instant.

        The four optional arguments all default to the exact behaviour this
        class shipped with, so Window 6's call is unchanged in every byte:

        ``out``       where the frame lands.  Defaults to ``still_at(at_s)``,
                      the named moment.  §9.7's strip passes a slot instead.
        ``max_w``     the scale cap.  ``None`` means ``theme.STILL_MAX_W``.
        ``quality``   ffmpeg ``-q:v``.
        ``search``    frames to look at before choosing one; 0 obeys the mark.

        **The default still obeys the timestamp, and that is the point.**  The
        rule this class was written with was never "a cutter must not improve
        on its mark" — it was that *the Top 4's* cut must not, because the user
        chose that moment.  §9.7's strip is the opposite case: the app chose
        those five marks out of nothing, so it may look for a better frame near
        them.  Making that a property of the CALL rather than of the class is
        what lets both live behind one lot of process plumbing.
        """
        self.cancel()
        if source is None or not source.path:
            self.last_failure_was_film = False
            self.failed.emit("No copy of this title has been probed.")
            return

        self._source = source
        self._at_s = max(0.0, float(at_s))
        self._max_w = (theme.STILL_MAX_W if max_w is None else int(max_w))
        self._quality = int(quality)
        self._search = max(0, int(search))
        named_moment = out is None
        out = Path(out) if out is not None else source.still_at(self._at_s)
        self._out = str(out)

        # **The named moments get the invalidation the strip has always had.**
        # ``at_*.jpg`` is keyed by ``file_id`` and the timestamp and nothing
        # else, while ``crop.json`` and ``strip.json`` both carry
        # ``probe_signature`` — so re-encoding a file in place (Scan keeps the
        # ``file_id`` deliberately, Probe rewrites the signature) left the Top 4
        # showing a frame cut from a film that is gone, for ever, and re-picking
        # the same second short-circuited on the stale JPEG below and reported
        # success.  The strip is excluded because ``StripCutter`` stamps and
        # clears its own five slots before it calls this.
        if named_moment:
            invalidate_named_moments(source)

        # **The cache is asked before the film is.**  A frame already cut is an
        # answer whether or not the drive it came off is plugged in — the whole
        # point of keeping it — so checking the source file first would refuse
        # to show a picture that is sitting right there.
        #
        # And a hit is a hit only if the bytes are a PICTURE.  Testing size
        # alone let a truncated file — a write caught by a full disk — report
        # success for ever: the window enabled Add over a preview reading "No
        # frame yet", and re-cutting the same moment short-circuited on the same
        # bad file, so nothing could repair it.
        if readable(self._out):
            self.finished.emit(self._out)
            return
        if out.exists():
            forget_pixmap(self._out)
            try:
                out.unlink()
            except OSError:
                pass

        self.last_failure_was_film = False
        if not Path(source.path).is_file():
            self.failed.emit("The file this title was matched to is not there.")
            return

        try:
            self._exe = find_ffmpeg(self._data_dir)
        except FfmpegMissing as exc:
            self.failed.emit(str(exc))
            return

        try:
            out.parent.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            self.failed.emit("Could not write to the stills folder: %s" % exc)
            return

        self.started.emit()
        cached = self._crop_cached(source)
        if cached is not None:
            self._crop = cached
            self._start_cut()
            return
        self._detected = []
        self._pending = list(CROP_SAMPLES)
        self._start_next_crop()

    def cancel(self) -> None:
        """Kill whatever is running.  Nobody is waiting for the answer."""
        self._stage = ""
        self._pending = []
        if self._proc is not None:
            # Cleared FIRST: every handler checks ``self._proc is not proc`` and
            # returns, so the kill below cannot re-enter through ``finished``.
            proc, self._proc = self._proc, None
            proc.kill()
            proc.deleteLater()

    # ----------------------------------------------------------------- crop
    def _start_next_crop(self):
        if not self._pending:
            self._settle_and_cut()
            return
        where = self._pending.pop(0)
        duration = self._source.duration_s or 0.0
        # With no probed length there is nothing to take a fraction of, so
        # sample from a fixed early-middle instead of guessing at a runtime.
        at = duration * where if duration > 0 else 120.0 * (where / 0.45)
        self._stage = "crop"
        self._run([
            "-hide_banner", "-nostdin",
            "-skip_frame", "nokey",
            "-ss", "%.3f" % at,
            "-i", self._source.path,
            "-t", str(CROP_WINDOW_S),
            "-map", "0:v:0", "-an", "-sn",
            "-vf", "cropdetect=24:2:0",
            "-f", "null", "-",
        ], self._on_crop_done)

    def _on_crop_done(self, _code, output):
        if self._stage != "crop":
            return
        self._detected.append(parse_cropdetect(output))
        self._start_next_crop()

    def _crop_path(self, source) -> Path:
        """``crop.json`` beside the frames, in the folder the source names."""
        if source.still_folder:
            return Path(source.still_folder) / "crop.json"
        return crop_json(source.file_id, self._data_dir)

    def _crop_cached(self, source):
        return picture_rect_from(self._crop_path(source),
                                 source.probe_signature)

    def _settle_and_cut(self):
        src = self._source
        rect = settle_crop(union_rects(self._detected), src.width, src.height)
        self._crop = PictureRect(rect, src.probe_signature)
        write_picture_rect(self._crop_path(src), self._crop)
        self._start_cut()

    # ------------------------------------------------------------------ cut
    def _start_cut(self):
        self._stage = "cut"
        self._run(["-hide_banner", "-nostdin", "-y"]
                  + self.cut_args(self._source, self._at_s, self._crop,
                                  self._out, max_w=self._max_w,
                                  quality=self._quality, search=self._search),
                  self._on_cut_done)

    @staticmethod
    def cut_args(source: StillSource, at_s: float, crop, out: str, *,
                 max_w: int = None, quality: int = 2,
                 search: int = 0) -> list:
        """The ffmpeg arguments for one frame.  Static so the smoke test can
        read them without starting a process.

        Four things in here are decisions rather than boilerplate:

        - **``-ss`` before ``-i``** — a keyframe seek instead of a pass over
          the file, which is the difference between milliseconds and seconds on
          a two-hour film.  Modern ffmpeg is accurate either way.
        - **``-map 0:v:0``** — the *first video stream*.  Cover art in an MP4
          is a video stream too, and without this an unlucky file yields its
          poster instead of its picture.
        - **``setsar=1``** after the scale, because anamorphic copies exist in
          a real library and would otherwise come out stretched.
        - **``min(max_w,iw)``** — a cap, never an upscale.  ``iw`` here is
          the width *after* cropping, so a scope film is capped on the picture
          rather than on its letterbox.
        - **``thumbnail=N`` goes AFTER the crop and BEFORE the scale**, when
          there is one.  After the crop so it scores the picture rather than
          the letterbox — a filter judging a frame that is a third black bar
          judges the bar too.  Before the scale so the scoring reads real
          pixels and only the one winner is ever resampled.

        ``-frames:v 1`` counts OUTPUT frames, so it still stops at one with a
        search in the chain: ``thumbnail`` swallows N frames and emits the best
        one, which is the single frame that reaches the encoder.
        """
        chain = []
        clause = crop.as_filter() if crop is not None else ""
        if clause:
            chain.append(clause)
        if search and int(search) > 1:
            chain.append("thumbnail=%d" % int(search))
        cap = theme.STILL_MAX_W if max_w is None else int(max_w)
        chain.append("scale='min(%d,iw)':-2:flags=lanczos" % cap)
        chain.append("setsar=1")
        return [
            "-ss", "%.3f" % max(0.0, float(at_s)),
            "-i", source.path,
            "-map", "0:v:0", "-an", "-sn",
            "-frames:v", "1",
            "-vf", ",".join(chain),
            "-q:v", str(int(quality)),
            out,
        ]

    def _on_cut_done(self, code, output):
        if self._stage != "cut":
            return
        self._stage = ""
        forget_pixmap(self._out)
        # Decoded, not merely present and non-empty: ffmpeg can exit 0 having
        # written a header and nothing else, and every reader downstream would
        # then be holding a path to something that is not a picture.
        if code == 0 and readable(self._out):
            self.finished.emit(self._out)
            return
        # The one place a sentence is built rather than passed through.  ffmpeg
        # writes paragraphs; the last non-empty line is the part that says what
        # went wrong, and the timestamp is what the user can act on.
        tail = [ln.strip() for ln in (output or "").splitlines() if ln.strip()]
        detail = tail[-1] if tail else ""
        # The one failure that is ABOUT the film: ffmpeg opened it, ran to
        # the end and wrote nothing a decoder accepts.
        self.last_failure_was_film = True
        self.failed.emit(
            "Could not read a frame at %s.%s"
            % (format_timestamp(self._at_s), (" " + detail) if detail else ""))

    # -------------------------------------------------------------- process
    def _run(self, args, done):
        # A watchdog, because ``RUN_TIMEOUT_MS`` was declared with a sentence
        # about corrupt files hanging a window and then never read: a wedged
        # ffmpeg left the status line on "Reading frame…" for ever, with Escape
        # the only way out and nothing on screen saying so.  A single-shot
        # QTimer is not an animation — §9.7 struck ``STILL_DWELL_MS``, which was
        # a timer for advancing a strip on its own, and this is a deadline.
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        timeout = QTimer(self)
        timeout.setSingleShot(True)
        timeout.setInterval(RUN_TIMEOUT_MS)
        # The same console-window suppression ``probe.py`` passes to
        # ``subprocess``, in ``QProcess``'s spelling.  Guarded twice because the
        # modifier hook exists only in the Windows build.
        if _NO_WINDOW and hasattr(proc, "setCreateProcessArgumentsModifier"):
            proc.setCreateProcessArgumentsModifier(
                lambda a: setattr(a, "flags", a.flags | _NO_WINDOW))
        self._proc = proc

        def _finished(code, _status):
            if self._proc is not proc:
                return                      # a cancel already replaced it
            timeout.stop()
            self._proc = None
            text = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")
            proc.deleteLater()
            done(code, text)

        def _expired():
            if self._proc is not proc:
                return
            self._proc = None
            self._stage = ""
            self._pending = []
            proc.kill()
            proc.deleteLater()
            # "May be damaged" — or may be on a drive that took twenty
            # seconds to wake.  Not recorded, for the same reason an unplugged
            # drive is not (``OUTCOME_UNREACHABLE``).
            self.last_failure_was_film = False
            self.failed.emit(
                "Gave up reading that frame after %d seconds — the file may be "
                "damaged." % (RUN_TIMEOUT_MS // 1000))

        def _error(err):
            if self._proc is not proc or err != QProcess.FailedToStart:
                return
            timeout.stop()
            self._proc = None
            self._stage = ""
            self._pending = []
            proc.deleteLater()
            self.last_failure_was_film = False
            self.failed.emit("ffmpeg would not start.")

        proc.finished.connect(_finished)
        proc.errorOccurred.connect(_error)
        timeout.timeout.connect(_expired)
        # No ``waitForStarted``: it blocks the GUI thread, and a cut runs up to
        # four processes, so a cold or virus-scanned ffmpeg froze the window for
        # as long as it took all of them to launch.  ``errorOccurred`` says the
        # same thing asynchronously.
        proc.start(self._exe, args)
        timeout.start()


#: Seconds before a whole strip run is abandoned, however many slots are left.
#: ``RUN_TIMEOUT_MS`` guards ONE ffmpeg, and a strip is up to eight of them —
#: three cropdetect samples and five cuts — so a file on a drive that has spun
#: down could hold the wash for 160 seconds with every individual run inside
#: its limit.  The band is a thing somebody is looking at; 45 s is already far
#: past the point where the answer would be welcome.
STRIP_TIMEOUT_MS = 45000


class StripCutter(QObject):
    """§9.7's five frames: one ``StillCutter``, driven slot by slot.

    **One cutter run five times, and not five cutters.**  ``StillCutter.cut``
    cancels whatever it was doing, so one instance cannot hold five runs; and
    five instances would be worse than inconvenient, because ``crop.json`` is
    written only after the three-sample pass completes — five cutters starting
    together on one file would each find no cached crop and run their own three
    samples, turning 3 cropdetect processes into 15.  In sequence the first cut
    pays for the crop and the other four inherit it.

    **It reports each slot as it lands rather than swapping once at the end.**
    Five cuts is around 5 seconds and the first is around 1.5, so waiting for
    all five spends 3.5 seconds showing the wash when there is a picture ready.
    The strip shows slot 1 the moment it exists and the segment bar fills in
    behind it.  This reverses §9.7's "one swap, no fade" — which was written
    when the swap was atomic — and it is still not an animation: each slot is
    one repaint, in its final position, with no timer and nothing moving.

    **A failed slot is skipped, not blanked.**  Once the user is looking at
    three frames, taking them away because the fourth failed is worse than
    keeping them, so the run continues and the strip compacts: four good cuts
    make a four-segment bar.  The marks are then no longer evenly spaced, which
    nothing on screen can show, because nothing on screen prints a timestamp.
    Zero good cuts leaves the wash and no bar, which is still "one still is not
    a strip".
    """

    #: One slot is on disk: its index (0-based) and its path.
    slot_ready = Signal(int, str)
    #: The run is over.  Carries every path that landed, in order — possibly
    #: fewer than five, possibly none.
    finished = Signal(tuple)

    def __init__(self, parent=None, data_dir=None):
        super().__init__(parent)
        self._cutter = StillCutter(self, data_dir)
        self._cutter.finished.connect(self._on_slot_done)
        self._cutter.failed.connect(self._on_slot_failed)
        self._deadline = QTimer(self)
        self._deadline.setSingleShot(True)
        self._deadline.setInterval(STRIP_TIMEOUT_MS)
        self._deadline.timeout.connect(self._expired)
        self._source = None
        self._marks = ()
        self._search = 0
        self._cut_w = 0
        self._quality = 2
        self._slot = 0
        self._paths = []
        self._running = False

    def set_data_dir(self, data_dir) -> None:
        self._cutter.set_data_dir(data_dir)

    def is_running(self) -> bool:
        return self._running

    def start(self, source: StillSource, marks, *, search: int,
              cut_w: int, quality: int) -> None:
        """Cut this file's strip, reporting each slot as it lands.

        ``marks`` is the **default** set — `theme.HL_STRIP_MARKS`.  What is
        actually cut is whatever the file's book already holds, slot by slot,
        with the defaults filling the gaps: a slot the user binned keeps the
        replacement it was given, and the other four keep theirs.  That is the
        whole of what makes §9.7's bin survive a band closing.
        """
        self.cancel()
        if source is None or not source.path:
            self.finished.emit(())
            return
        duration = float(source.duration_s or 0.0)
        if duration <= 0:
            # No probed length is nothing to take a fraction of.  The Top 4's
            # cutter can guess at a runtime because the user typed a real
            # timestamp; five percentages of an unknown length cannot be
            # guessed at all, so the strip declines rather than inventing one.
            self.finished.emit(())
            return

        self._source = source
        self._search = int(search)
        self._cut_w = int(cut_w)
        self._quality = int(quality)
        self._marks = self._settle_marks(tuple(marks))
        self._slot = 0
        self._paths = []
        self._running = True
        self._deadline.start()
        self._next()

    def cancel(self) -> None:
        """Stop.  Nobody is waiting for the answer — the band closed, or it was
        refilled with another title, or the bubble chose a different copy."""
        self._running = False
        self._deadline.stop()
        self._cutter.cancel()

    # -------------------------------------------------------------- the book
    def _settle_marks(self, defaults) -> tuple:
        """Decide what this run cuts, clear only the slots that changed, and
        stamp the book **before** cutting anything.

        **Targeted invalidation, not the sweep the module refuses to have.**
        The prohibition is on an authority that walks the cache deciding what
        nobody needs; this deletes exactly the frames of exactly the file it is
        about to re-cut, in the same breath, the way ``cut()`` already unlinks
        a JPEG that will not decode.

        **The stamp goes down first, and writing it at the END was a real
        bug.**  The run only reaches its end if nobody closes the band;
        ``cancel()`` does not.  A book written after the fact meant a band
        closed three frames in left three frames on disk with nothing beside
        them — and the next open, finding nothing, deleted all three and
        started over.  On a slow file a user who kept closing the band would
        never accumulate a strip at all, and nothing would look broken.

        **Slot by slot since 2026-08-25.**  A changed *rule* still clears
        everything, because every frame was cut with it.  A changed *mark*
        clears one slot, which is what lets §9.7's bin replace one moment
        without re-cutting the other four — and what stops a random
        replacement being redrawn on every open.
        """
        src = self._source
        book = read_strip_book(src.strip_json_at())
        rule = strip_rule(src.probe_signature, self._search, self._cut_w,
                          self._quality)
        stale_rule = book.get("rule") != rule
        live = list(book.get("strip_marks_live") or ())
        marks = tuple(live[i] if i < len(live) and not stale_rule else m
                      for i, m in enumerate(defaults))
        for slot, mark in enumerate(marks, start=1):
            was = live[slot - 1] if slot - 1 < len(live) else None
            if stale_rule or was is None or abs(was - mark) > 1e-9:
                path = src.strip_at(slot)
                forget_pixmap(str(path))
                try:
                    path.unlink()
                except OSError:
                    pass
        write_strip_book(src.strip_json_at(), {
            "rule": rule,
            "strip_marks_live": [round(float(m), 4) for m in marks],
            "strip_marks_discarded": ([] if stale_rule else
                                      list(book.get("strip_marks_discarded")
                                           or ())),
        })
        return marks

    def bin_slot(self, source: StillSource, slot: int, marks, *, search: int,
                 cut_w: int, quality: int, rng=None) -> float:
        """§9.7's bin: throw one slot's moment away and draw another.

        Returns the new mark, or ``0.0`` if it declined — an unknown length, a
        window with nothing left in it, or a run already going.  **It declines
        while the strip is running** rather than queueing behind it: this class
        drives ONE ``StillCutter`` in sequence, so a re-cut fired mid-run would
        either cancel the remaining slots or need a queue, and refusing the
        click deletes that whole class of race for one ``if``.  The band does
        not paint the bin during a run either, so the refusal is a floor under
        a control that is not there rather than a surprise.

        The old moment goes on the **discarded** list, which is what stops the
        draw handing it straight back and what stops the next open restoring
        it.  Nothing else in the app deletes a still; this does, and it deletes
        a cache file that regenerates itself rather than a fact about the user.
        """
        if self._running or source is None or not source.path:
            return 0.0
        duration = float(source.duration_s or 0.0)
        if duration <= 0 or not 1 <= slot <= len(marks):
            return 0.0
        book = read_strip_book(source.strip_json_at())
        rule = strip_rule(source.probe_signature, int(search), int(cut_w),
                          int(quality))
        live = list(book.get("strip_marks_live") or ())
        if book.get("rule") != rule or len(live) != len(marks):
            live = [float(m) for m in marks]
        gone = list(book.get("strip_marks_discarded") or ())
        window = (min(marks), max(marks))
        import random as _random
        fresh = draw_replacement_mark(duration, list(live) + list(gone),
                                      window, rng or _random)
        if not fresh:
            return 0.0
        gone.append(live[slot - 1])
        live[slot - 1] = fresh
        path = source.strip_at(slot)
        forget_pixmap(str(path))
        try:
            path.unlink()
        except OSError:
            pass
        write_strip_book(source.strip_json_at(), {
            "rule": rule,
            "strip_marks_live": [round(float(m), 4) for m in live],
            "strip_marks_discarded": [round(float(m), 4) for m in gone],
        })
        return fresh

    # ------------------------------------------------------------- the slots
    def _next(self) -> None:
        if not self._running:
            return
        if self._slot >= len(self._marks):
            self._done()
            return
        slot = self._slot
        out = self._source.strip_at(slot + 1)
        at = float(self._source.duration_s) * float(self._marks[slot])
        self._cutter.cut(self._source, at, out, max_w=self._cut_w,
                         quality=self._quality, search=self._search)

    def _advance(self) -> None:
        self._slot += 1
        self._next()

    def _on_slot_done(self, path: str) -> None:
        if not self._running:
            return
        index = self._slot
        self._paths.append(path)
        self.slot_ready.emit(index, path)
        self._advance()

    def _on_slot_failed(self, _message: str) -> None:
        # Skipped, not fatal — see the class docstring.  The message is
        # dropped rather than relayed: the band has no error role (§2), and a
        # strip that quietly has four frames is not something to report.
        if not self._running:
            return
        self._advance()

    def _expired(self) -> None:
        # Keep whatever landed.  A deadline is not a failure of the frames
        # already on screen.
        if not self._running:
            return
        self._cutter.cancel()
        self._done()

    def _done(self) -> None:
        self._running = False
        self._deadline.stop()
        self.finished.emit(tuple(self._paths))


# ============================================================== the picture

@dataclass(frozen=True)
class StillView:
    """A cut frame **and how it is framed** inside a shape.

    The three numbers are the ones ``MediaRef`` stores, and they are in
    **source-image fractions**, never pixels.  That is what lets one stored
    framing draw correctly in Home's 176 × 170 triangle, the picker's 96 × 92
    one and Window 7's 352 × 340 one without any of them agreeing about size —
    and it survives those numbers changing.

    ``zoom`` is a multiple of *cover fit*: 1.0 is the smallest scale at which
    the picture covers the shape's bounding box.  Below 1 the picture is
    smaller than the box and black shows around it, which is allowed and
    sometimes wanted — a whole scope frame inside a near-square triangle is a
    legitimate answer, and the constrained version could not express it.
    """

    path: str
    focus_x: float = 0.5
    focus_y: float = 0.5
    zoom: float = 1.0

    def clamped(self) -> "StillView":
        return StillView(self.path,
                         float(self.focus_x), float(self.focus_y),
                         clamp_zoom(self.zoom))


def view_for_ref(library, ref):
    """The one bridge between a stored ref and a picture on screen.

    Given whatever ``Library`` is around and one ``MediaRef``, answer the
    ``StillView`` its triangle should draw, or ``None``.  Both Home and the
    picker call this, and it lives here rather than on either of them because
    two copies of "which file, therefore which folder, therefore which file
    name" is exactly the drift §16 keeps recording.

    Duck-typed on purpose: it wants ``still_at_s``, ``still_frame()`` and
    ``media_id`` from the ref and ``still_source`` from the library, and
    nothing else.  That is what keeps this module free of an import from the
    profile — it is glue, and glue that knows both sides by name is a knot.

    ``None`` for every ordinary absence: no ref, no chosen moment, no library,
    no probed copy, no file on disk.  A caller that gets ``None`` paints the
    wash, which is what the slot looked like before anyone asked for a picture.
    """
    if ref is None or getattr(ref, "still_at_s", None) is None:
        return None
    if library is None:
        return None
    try:
        source = library.still_source(ref.media_id)
    except Exception:
        return None
    if source is None:
        return None
    # Through the source, not through ``still_path``: the source carries the
    # folder the LIBRARY resolved, and the library is the object that was
    # handed a data folder.  Deriving it here from the process default is how a
    # smoke test pointed at a temporary folder ends up reading the real one.
    path = source.still_at(ref.still_at_s)
    if not path.is_file():
        return None
    focus_x, focus_y, zoom = ref.still_frame()
    return StillView(str(path), focus_x, focus_y, zoom)


def clamp_zoom(zoom) -> float:
    """The only thing about a framing that is clamped at all.

    Pan is deliberately not: §5 settled that the mode is *forgiving*, so the
    picture may be pushed clean off the triangle and the triangle goes black.
    A double-click brings it back, which makes an unbounded pan recoverable
    rather than dangerous.  Zoom is bounded only because the two ends are
    meaningless — nothing is visible below a quarter, and above eight you are
    inspecting a pixel rather than framing a shot.
    """
    try:
        z = float(zoom)
    except (TypeError, ValueError):
        return 1.0
    if z != z or z in (float("inf"), float("-inf")):   # NaN and infinities
        return 1.0
    return max(theme.STILL_ZOOM_MIN, min(theme.STILL_ZOOM_MAX, z))


# A tiny cache, because a triangle repaints on every hover change and decoding
# a 2,560 px JPEG per repaint is not free.  Eviction is oldest-first because
# there is no access pattern worth tracking at this size.
#
# **Sixteen and not eight, and the eight was a real bug waiting.**  The working
# set was counted as four Top 4 slots on Home, the same four in the picker and
# one in each of Windows 6 and 7 — and then §9.7's strip arrived wanting FIVE
# more.  Nine live entries in eight slots means the strip evicts a Top 4 frame
# on every band open and the Top 4 evicts the strip straight back, so both
# re-decode from disk on every repaint, for ever, with nothing failing.
#
# The extra eight slots are cheap where it matters: a strip frame is 608 px
# (~0.8 MB decoded), so the five cost about 4 MB. A Top 4 frame at
# STILL_MAX_W is ~14 MB, which is what actually sets this cache's ceiling —
# raising the count further would buy misses back at real expense.
_PIXMAP_CACHE: dict = {}
_PIXMAP_CACHE_MAX = 16


def pixmap_for(path: str):
    """The still at ``path`` as a ``QPixmap``, or ``None``.

    Keyed by path **and mtime**, so a re-cut frame at the same timestamp — the
    one case where a still changes under a live widget — is not served stale.
    """
    if not path:
        return None
    try:
        stamp = os.stat(path).st_mtime_ns
    except OSError:
        forget_pixmap(path)
        return None
    hit = _PIXMAP_CACHE.get(path)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    pix = QPixmap(path)
    if pix.isNull():
        forget_pixmap(path)
        return None
    if len(_PIXMAP_CACHE) >= _PIXMAP_CACHE_MAX:
        _PIXMAP_CACHE.pop(next(iter(_PIXMAP_CACHE)), None)
    _PIXMAP_CACHE[path] = (stamp, pix)
    return pix


def readable(path: str) -> bool:
    """Is there a **decodable picture** at ``path``?

    The one question worth asking about a still, and it is not "does the file
    exist and is it bigger than nothing".  A JPEG whose write was interrupted is
    both of those and is not a picture; treating it as one is how a bad frame
    becomes permanent, since re-cutting the same moment finds the same file.
    """
    return pixmap_for(path) is not None


def forget_pixmap(path: str) -> None:
    _PIXMAP_CACHE.pop(path, None)


def clear_pixmaps() -> None:
    _PIXMAP_CACHE.clear()


def cover_scale(box: QRectF, pix_w: float, pix_h: float) -> float:
    """The scale at which the picture just covers ``box``.  ``zoom`` 1.0."""
    if pix_w <= 0 or pix_h <= 0 or box.width() <= 0 or box.height() <= 0:
        return 1.0
    return max(box.width() / pix_w, box.height() / pix_h)


def target_rect_for(box: QRectF, pix_w: float, pix_h: float,
                    view: StillView) -> QRectF:
    """Where the **whole** picture lands inside ``box``, at this framing.

    The whole picture, and not a source rectangle cut out of it, because the
    framing is forgiving: at ``zoom`` below 1, or panned far enough, the source
    rectangle would fall partly or wholly outside the image, which is a thing
    ``drawPixmap``'s three-argument form has no sensible answer for.  Scaling
    the whole pixmap into a target and letting the painter clip is correct for
    every framing, including the ones that show nothing at all.

    The point at ``(focus_x, focus_y)`` of the source lands on the centre of
    ``box`` — which is what makes zoom automatically happen *about the shape's
    centre* with no extra arithmetic.
    """
    scale = cover_scale(box, pix_w, pix_h) * clamp_zoom(view.zoom)
    dw = pix_w * scale
    dh = pix_h * scale
    left = box.center().x() - float(view.focus_x) * dw
    top = box.center().y() - float(view.focus_y) * dh
    return QRectF(left, top, dw, dh)


def paint_still(p: QPainter, box: QRectF, shape, view: StillView) -> bool:
    """Draw ``view`` inside ``shape``, black wherever the picture is not.

    ``shape`` is a ``QPolygonF`` — every caller so far is a triangle — and
    ``box`` is the rectangle the framing is computed against, normally the
    polygon's bounding rectangle.  Returns False when there is no picture to
    draw, which is the caller's cue to fall back to ``paint_wash``.

    The black is painted **first and across the whole shape**, then the picture
    over it.  One fill and one draw, no arithmetic about which part is
    uncovered, and it is right for every framing including a picture panned
    entirely out of view.
    """
    if view is None or not view.path:
        return False
    pix = pixmap_for(view.path)
    if pix is None:
        return False
    path = QPainterPath()
    path.addPolygon(shape)
    path.closeSubpath()
    p.save()
    p.setClipPath(path)
    p.fillRect(path.boundingRect(), QColor(theme.STILL_VOID))
    p.drawPixmap(target_rect_for(box, pix.width(), pix.height(), view), pix,
                 QRectF(0, 0, pix.width(), pix.height()))
    p.restore()
    return True


# ============================================== §24 the tile picture

#: The same 15–75 % of the running time §9.7's strip uses, and it is imported
#: rather than restated: before 15 % is idents, a black hold and titles that
#: all look alike, and after 75 % is a spoiler shown to somebody who has not
#: decided to watch yet.  A second copy of this pair would drift.
TILE_PICTURE_WINDOW = (theme.HL_STRIP_MARKS[0], theme.HL_STRIP_MARKS[-1])

#: Qt's JPEG quality is 0–100 and **higher is better**, which is the opposite
#: of ffmpeg's ``-q:v``.  Spelled out because the two numbers sit four lines
#: apart in this module and swapping them silently halves or doubles the file.
TILE_SAVE_QUALITY = 88


def derive_tile(src, out, max_w: int) -> bool:
    """Make a tile picture out of a frame **already on disk**.  No ffmpeg.

    This is the cheap half of §24 and it is why choosing a frame from the band
    is instant: the strip's ``{slot}.jpg`` is 608 px and already cropped
    through ``crop.json``, and a tile wants 300 — so the whole operation is a
    decode, a scale and a save, with no process, no drive seek and nothing to
    wait for.

    ``QImage`` and not ``QPixmap``: a pixmap needs a ``QGuiApplication`` and
    this is backend code that a headless caller must be able to run.

    **Never upscales.**  A source narrower than ``max_w`` is saved as it is,
    for ``STILL_MAX_W``'s reason — a cap is not a target.
    """
    out = Path(out)
    image = QImage(str(src))
    if image.isNull():
        return False
    if image.width() > int(max_w):
        image = image.scaledToWidth(int(max_w), Qt.SmoothTransformation)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    if not image.save(str(out), "JPG", TILE_SAVE_QUALITY):
        return False
    forget_pixmap(str(out))
    return True


class TilePictureQueue(QObject):
    """Fills in tile pictures over time, one title at a time — §24.

    **Not a stage.**  §16.8 fixes the job vocabulary at ``scan · probe ·
    match`` and `StillCutter` already records that a still is none of them.
    This is the same argument at library scale: 4,447 titles is a couple of
    hours of ffmpeg, which is exactly the size that tempts somebody to add a
    fourth stage, and the answer is a queue that never blocks anything plus a
    button in Manage Data for the evening you want it finished.

    **One cutter, in sequence.**  `StripCutter` already learned this at five
    frames: parallel cutters run three ``cropdetect`` passes each instead of
    sharing one cached rectangle.  At a hundred tiles the same mistake is a
    hundred times worse.

    The order is the caller's and it is the paint order, so what is on screen
    is what gets made.  A page hands over its whole list in ONE call rather
    than a hundred tiles each asking: a tile must not learn that ffmpeg exists.
    """

    #: A title now has a picture on disk.  ``(media_id, path)``.  Broadcast,
    #: because the same film sits in up to three of Explore's rows and every
    #: one of them has to repaint — **and because a rail REBUILD is the wrong
    #: answer**: ``RailPool`` re-deals, so rebuilding to show a picture would
    #: reshuffle the row under the cursor.
    picture_ready = Signal(str, str)
    #: Nothing left to do.  Manage Data listens; nothing else needs to.
    drained = Signal()

    def __init__(self, parent=None, data_dir=None):
        super().__init__(parent)
        self._cutter = StillCutter(self, data_dir=data_dir)
        self._cutter.finished.connect(self._on_cut_finished)
        self._cutter.failed.connect(self._on_cut_failed)
        self._store = None
        self._source_for = None
        self._pending = []
        self._seen = set()
        self._suspended = False
        self._live = None          # (media_id, source, at_s) while cutting
        self._rng = None

    # ---------------------------------------------------------- the seams
    def set_store(self, store) -> None:
        self._store = store

    def set_source_for(self, source_for) -> None:
        """Late-bind what answers *which file are this title's frames from*.

        ``HighlightPanel.set_strip_source_for``'s shape, and deliberately the
        SAME callable: the tile picture and the band's strip must come out of
        one file or a title would show one frame in the rail and five from a
        different encode when you opened it.
        """
        self._source_for = source_for

    def set_rng(self, rng) -> None:
        """Pin the draw.  A random mark asserted by equality is a check that
        cannot fail, so the smoke test injects a source instead —
        ``draw_replacement_mark``'s own rule, one layer up."""
        self._rng = rng

    def set_data_dir(self, data_dir) -> None:
        self._cutter.set_data_dir(data_dir)

    # --------------------------------------------------------- the driving
    def submit(self, media_ids) -> None:
        """Replace what is waiting with ``media_ids``, in this order.

        **Replace and not append.**  The list is the page's answer to *what is
        on screen*, and a queue that accumulated every page ever visited would
        spend the evening cutting frames for a rail nobody is looking at.  A
        cut already in flight is left alone: killing it throws away up to three
        ``cropdetect`` passes that are one second from being cached for ever.
        """
        want = []
        seen = set()
        for media_id in (media_ids or ()):
            media_id = str(media_id or "")
            if media_id and media_id not in seen:
                seen.add(media_id)
                want.append(media_id)
        self._pending = [m for m in want if m not in self._seen]
        self._kick()

    def suspend(self, on: bool) -> None:
        """Stop while the player is up.

        libVLC is decoding through vmem; an ffmpeg process seeking a different
        file on the same drive is the worst neighbour it could have.  A cut in
        flight is cancelled here rather than allowed to finish — this is the
        one case where the cropdetect work is worth losing.
        """
        on = bool(on)
        if self._suspended == on:
            return
        self._suspended = on
        if on:
            self._cutter.cancel()
            self._live = None
        else:
            self._kick()

    def is_suspended(self) -> bool:
        return self._suspended

    def pending(self) -> tuple:
        return tuple(self._pending)

    def is_running(self) -> bool:
        return self._live is not None

    def cancel(self) -> None:
        """Leaving the page.  What was queued for it is not wanted."""
        self._pending = []
        self._cutter.cancel()
        self._live = None

    def forget(self, media_id: str) -> None:
        """Let this title be attempted again in this session — what *revert to
        automatic* and a bin both need, since ``_seen`` would otherwise refuse
        to look at it twice."""
        self._seen.discard(str(media_id or ""))

    # --------------------------------------------------------- the machine
    def _kick(self) -> None:
        # Yielding through the event loop rather than looping here: a run of
        # harvests is synchronous and a hundred of them in one slot would
        # freeze the rail they are filling.
        if self._pending and not self._live and not self._suspended:
            QTimer.singleShot(0, self._step)

    def _step(self) -> None:
        if self._suspended or self._live or not self._pending:
            if not self._pending and not self._live:
                self.drained.emit()
            return
        media_id = self._pending.pop(0)
        self._seen.add(media_id)
        if self._begin(media_id):
            return                      # a cut is running; it will re-kick
        self._kick()

    def _begin(self, media_id: str) -> bool:
        """Do whatever this title needs.  True when a cut was started.

        The ladder is cheapest-first and every rung except the last costs no
        ffmpeg at all.
        """
        source = self._source_for(media_id) if self._source_for else None
        if source is None:
            return False
        # **An unreachable file is not an attempt.**  Unplug the TV drive and
        # seven thousand titles would otherwise be marked tried, once, for
        # ever.  Nothing about the title changed; only the moment did.
        try:
            reachable = Path(source.path).is_file()
        except OSError:
            reachable = False
        if not reachable:
            return False

        record = self._store.record(media_id) if self._store else None
        if record is not None:
            at_s = float(record["still_at_ms"]) / 1000.0
            out = source.tile_at(at_s)
            if readable(str(out)):
                self.picture_ready.emit(media_id, str(out))
                return False
            # The record survived a cache clear, which is the whole point of
            # keeping the two apart.  Re-make the picture from the moment.
            if int(record["still_file_id"]) == int(source.file_id):
                return self._remake(media_id, source, at_s)

        harvested = self._harvest(media_id, source)
        if harvested:
            return False
        return self._cut_fresh(media_id, source)

    def _harvest(self, media_id: str, source) -> bool:
        """Make a tile picture out of frames this file already has.

        **The free rung, and the one most likely to be skipped.**  Every band
        that has ever been opened left five frames behind and every Top 4 pick
        left one; those are tile pictures for the cost of a directory listing,
        and they are the titles the household actually looks at, which is also
        the order the queue would have wanted anyway.

        A person's own moment wins: ``at_*.jpg`` was chosen in Window 6, the
        strip's slots were guessed.
        """
        folder = Path(source.still_folder) if source.still_folder \
            else still_dir(source.file_id)
        refused = set()
        if self._store:
            refused = set(round(s * 1000.0) for s in
                          self._store.discarded_seconds(media_id,
                                                        source.file_id))
        candidates = []
        try:
            for frame in sorted(folder.glob("at_*.jpg")):
                try:
                    candidates.append((int(frame.stem[3:]), frame))
                except ValueError:
                    continue
        except OSError:
            candidates = []
        book = read_strip_book(source.strip_json_at())
        marks = book.get("strip_marks_live") or ()
        duration_s = float(source.duration_s or 0.0)
        if duration_s > 0:
            for slot, mark in enumerate(marks, start=1):
                frame = source.strip_at(slot)
                if readable(str(frame)):
                    candidates.append((round(float(mark) * duration_s * 1000.0),
                                       Path(frame)))
        for at_ms, frame in candidates:
            if at_ms in refused:
                continue
            out = source.tile_at(at_ms / 1000.0)
            if not readable(str(out)) and not derive_tile(
                    frame, out, theme.TILE_STILL_CUT_W):
                continue
            if self._store:
                self._store.set_picture(media_id, source.file_id, at_ms)
                self._store.note_attempt(media_id, source.file_id,
                                         source.probe_signature,
                                         _OUTCOME_OK)
            self.picture_ready.emit(media_id, str(out))
            return True
        return False

    def _remake(self, media_id: str, source, at_s: float) -> bool:
        """Re-cut a moment the record already names.

        **It obeys; it does not improve.**  ``search=0``, for the reason
        `StillCutter`'s docstring gives about the Top 4: the moment is already
        decided, and moving to a more photogenic neighbour would answer a
        question nobody asked.  Only a fresh guess gets to search.
        """
        self._live = (media_id, source, at_s)
        self._cutter.cut(source, at_s, out=str(source.tile_at(at_s)),
                         max_w=theme.TILE_STILL_CUT_W,
                         quality=theme.TILE_STILL_QUALITY, search=0)
        return True

    def _cut_fresh(self, media_id: str, source) -> bool:
        duration_s = float(source.duration_s or 0.0)
        if duration_s <= 0:
            return False
        if self._store and not self._store.may_attempt(
                media_id, source.file_id, source.probe_signature):
            return False
        used = ()
        if self._store:
            # ``draw_replacement_mark`` works in FRACTIONS of the runtime; the
            # store keeps seconds, because a moment is a moment whatever the
            # film is.  The conversion belongs here, at the one boundary.
            used = tuple(s / duration_s for s in
                         self._store.discarded_seconds(media_id,
                                                       source.file_id))
        import random as _random
        mark = draw_replacement_mark(duration_s, used, TILE_PICTURE_WINDOW,
                                     self._rng or _random)
        if not mark:
            return False
        at_s = mark * duration_s
        self._live = (media_id, source, at_s)
        self._cutter.cut(source, at_s, out=str(source.tile_at(at_s)),
                         max_w=theme.TILE_STILL_CUT_W,
                         quality=theme.TILE_STILL_QUALITY,
                         search=theme.HL_STRIP_SEARCH)
        return True

    def _on_cut_finished(self, path: str) -> None:
        live, self._live = self._live, None
        if live is None:
            return
        media_id, source, at_s = live
        if self._store:
            self._store.set_picture(media_id, source.file_id,
                                    round(at_s * 1000.0))
            self._store.note_attempt(media_id, source.file_id,
                                     source.probe_signature, _OUTCOME_OK)
        self.picture_ready.emit(media_id, str(path))
        self._kick()

    def _on_cut_failed(self, _message: str) -> None:
        """A cut that did not land.  **Recorded only when the film is the
        reason** — ``StillCutter.last_failure_was_film``; every other failure
        is the moment's (no ffmpeg, a sleeping drive, a watchdog) and takes
        ``OUTCOME_UNREACHABLE``'s answer, which is no record at all, so the
        title is asked again next time it is dealt.  A title that was found
        to have no frame is not retried until its ``probe_signature`` moves,
        as before."""
        live, self._live = self._live, None
        if live is not None and self._store:
            media_id, source, _at = live
            outcome = (_OUTCOME_NO_FRAME
                       if self._cutter.last_failure_was_film
                       else _OUTCOME_UNREACHABLE)
            self._store.note_attempt(media_id, source.file_id,
                                     source.probe_signature, outcome)
        self._kick()


# Imported by value rather than by module so this file keeps its one-way
# dependency: ``title_still`` may not import ``stills`` and does not.
from .title_still import OUTCOME_NO_FRAME as _OUTCOME_NO_FRAME  # noqa: E402
from .title_still import OUTCOME_UNREACHABLE as _OUTCOME_UNREACHABLE  # noqa: E402
from .title_still import OUTCOME_OK as _OUTCOME_OK  # noqa: E402
