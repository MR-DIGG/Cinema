"""The end roll — §18.16: knowing, while a film plays, that its credits have
started, so the player can offer the ``Logged`` control at the moment it is
worth pressing.

**The test is the frame's border, not the frame** — Ian's proposal of
2026-08-31, read the way he wrote it: *"a solid border of black pixels
holding"*.  Credits are typeset inside the title-safe area, the central ~80 %
of the picture, by the broadcast convention every roll follows whether it
scrolls, stacks two columns or holds a card.  So the margin ring is empty BY
THE RULE THE CREDITS THEMSELVES OBEY, and on a black-ground roll empty means
black.  The middle of a credits frame is unpredictable; the ring is black in
every one of them.  That is why this never looks at the whole frame.

**It runs live, on the picture the player is already showing** (Ian's call,
2026-09-05, over an offline ffmpeg pass).  ``PlayerPage`` asks libVLC for a
tiny snapshot once a second inside the window and hands the frame here; this
module never opens a file, never runs a process, and never touches Qt beyond
reading a ``QImage`` into a luma plane.  So there is no cache, no second
decode, and no ffmpeg seeking a USB drive the film is streaming from.  The
cost is that the answer comes ``END_ROLL_HOLD_S`` after the roll starts rather
than at its first frame — which is when the control is wanted anyway.

**Four things the plain proposal would have got wrong**, and what each costs:

1. **The letterbox.**  A 2.39:1 film in a 16:9 container has a solid black
   border for its entire runtime; so does a pillarboxed 4:3 episode.  The
   ring is measured on the border of the PICTURE, not the frame: the box is
   seeded from ``stills``' ``crop.json`` when the file has one, and grown
   live from the union of every frame's own ink box — a credits frame never
   extends past the picture, so the union only ever settles on it.
2. **"Solid" is two numbers or it never fires, silently.**  Limited range puts
   black at 16 and not 0, grain and compression noise move it, stray edge
   lines exist.  A pixel is black when it sits within ``END_ROLL_BLACK_MAX``
   of the frame's own floor (its darkest pixel, never taken above
   ``END_ROLL_FLOOR_MAX``), and an edge is black when ``END_ROLL_EDGE_SHARE``
   of its ring pixels are.
3. **Four edges, judged separately** — top, left and right must be black;
   **the bottom is excused**, because burnt-in subtitles, a corner logo and a
   channel bug all live there.  Which edge disagreed is kept on the reading:
   it is the useful debugging fact.
4. **The hold is 25 s, and a longer hold is free.**  A vignetted night shot, a
   dissolve, a doorway framing all hold a black border for about one shot —
   five seconds.  Rolls run minutes.  Ten per cent of a run's samples may
   fail (an ident, an ISRC card, a photograph) without breaking it.

**A wholly black frame is neutral.**  It is neither a credits frame nor a
film frame: the fade before the roll, the gap between two cards — and, on a
machine whose snapshot path hands back nothing, every frame.  Blank frames
never start a run and never count toward one, so a picture that is not
reaching this module cannot produce a false yes; it produces silence.  A roll
frame must carry ink (``END_ROLL_INK_MIN`` of the interior above
``END_ROLL_INK_LEVEL``) for the same reason.

**What it will miss, by design:** credits over footage or outtakes, and
white-ground credits.  A miss emits nothing, and the control is still one
keypress away by the ordinary route.

Behaviour constants live here and not in ``theme.py`` (§18.8): a hold in
seconds and a luma level are not pixels at the artboard.
``END_ROLL_SNAP_W`` is a snapshot size, not a layout size, for the same reason.
"""

from dataclasses import dataclass


# --------------------------------------------------------------- behaviour
#: Sampling begins this far from the end, as a fraction of the file's length.
#: Wider than the "last 5 %" of the proposal: the median film in the library
#: is 101.9 min and an eight-minute crawl is 8 % of it, and a series episode
#: at 22 min has its roll inside the last 10 %.  Live, a wider window costs
#: only exposure to dark scenes, which the hold absorbs.
END_ROLL_WINDOW = 0.25
#: Seconds of PLAYBACK between samples — position, not wall time, so a pause
#: samples nothing and a 2× rate samples every two seconds of film.
END_ROLL_SAMPLE_S = 1.0
#: The snapshot's width in pixels; the height follows the source's aspect.
#: Decoding is not the cost here (libVLC has the frame), the copy and the PNG
#: are, and 160 across is enough for a 6 % ring to be ten pixels wide.
END_ROLL_SNAP_W = 160
#: The ring's width, as a fraction of the picture's width (for the side
#: edges) and height (top and bottom).  Inside title-safe's 10 % margin,
#: outside the outermost pixels, which ``END_ROLL_RING_INSET`` skips.
END_ROLL_RING = 0.06
END_ROLL_RING_INSET = 1
#: A pixel is black when its luma sits within this of the frame's floor.
#: Six on 0–255 is ~2 % of full scale, the study's number.
END_ROLL_BLACK_MAX = 6
#: The floor is the frame's darkest pixel, but never above this: a frame with
#: no black in it at all (a bright scene) must not have its brightest-dark
#: pixel promoted to "black".  24 clears limited range's 16 with noise.
END_ROLL_FLOOR_MAX = 24
#: Share of an edge's ring pixels that must be black for the edge to be.
END_ROLL_EDGE_SHARE = 0.99
#: A roll frame has type in it: this share of the interior's pixels must sit
#: above ``END_ROLL_INK_LEVEL``.  0.2 % of a 160 × 90 interior is ~25 pixels —
#: one short line of credits at this scale.
END_ROLL_INK_MIN = 0.002
END_ROLL_INK_LEVEL = 64
#: How long the border must hold before the roll is called, in seconds of
#: playback, and the fewest roll samples a run needs — the second guards a
#: run that spanned the hold on two samples and a seek.
END_ROLL_HOLD_S = 25.0
END_ROLL_HOLD_MIN_SAMPLES = 10
#: Share of a run's counted samples that may fail before the run breaks.
END_ROLL_RUN_SLACK = 0.10
#: A position jump larger than this between samples is a seek: the run is
#: discarded, because a border that held on either side of a jump did not
#: hold across it.
END_ROLL_SEEK_GAP_S = 5.0

#: The three verdicts a frame can get.  Strings, so a reading prints itself.
VERDICT_ROLL = "roll"
VERDICT_FILM = "film"
VERDICT_BLANK = "blank"

EDGE_NAMES = ("top", "bottom", "left", "right")
#: The edges that must be black.  ``bottom`` is excused — see the module
#: docstring.
EDGES_REQUIRED = ("top", "left", "right")


# ------------------------------------------------------------------ frames

@dataclass(frozen=True)
class LumaPlane:
    """One frame as 8-bit luma, row-major.  ``rows`` holds ``height`` objects
    of ``width`` bytes each — ``bytes``, so a row indexes to an int."""

    width: int
    height: int
    rows: tuple

    def pixel(self, x: int, y: int) -> int:
        return self.rows[y][x]


def luma_plane_from_image(image) -> "LumaPlane | None":
    """A ``QImage`` → ``LumaPlane``, or ``None`` for a null image.

    The one place this module touches Qt.  Grayscale8 is Qt's own luma
    conversion; the rows are copied out through ``bytesPerLine`` because a
    scanline is padded to four bytes and ``width`` is not.
    """
    if image is None or image.isNull():
        return None
    from PySide6.QtGui import QImage

    grey = image.convertToFormat(QImage.Format_Grayscale8)
    w, h = grey.width(), grey.height()
    if w <= 0 or h <= 0:
        return None
    stride = grey.bytesPerLine()
    raw = bytes(grey.constBits())
    rows = tuple(raw[y * stride:y * stride + w] for y in range(h))
    if len(rows) != h or any(len(r) != w for r in rows):
        return None
    return LumaPlane(w, h, rows)


def plane_from_rows(rows) -> LumaPlane:
    """A plane from an iterable of iterables of ints — the test's way in."""
    rows = tuple(bytes(bytearray(int(v) for v in row)) for row in rows)
    if not rows:
        return LumaPlane(0, 0, ())
    return LumaPlane(len(rows[0]), len(rows), rows)


# ------------------------------------------------------------------- boxes

def frame_floor(plane: LumaPlane) -> int:
    """The frame's darkest pixel, capped at ``END_ROLL_FLOOR_MAX``."""
    darkest = 255
    for row in plane.rows:
        m = min(row)
        if m < darkest:
            darkest = m
            if darkest == 0:
                break
    return min(darkest, END_ROLL_FLOOR_MAX)


def ink_box(plane: LumaPlane, cut: int):
    """The bounding box ``(x, y, w, h)`` of every pixel brighter than ``cut``,
    or ``None`` when nothing is.  This is ``cropdetect`` in eight lines: the
    picture is where the light is, and the bars are where it never is."""
    top = bottom = left = right = None
    for y, row in enumerate(plane.rows):
        xs = [x for x, v in enumerate(row) if v > cut]
        if not xs:
            continue
        if top is None:
            top = y
        bottom = y
        lo, hi = xs[0], xs[-1]
        left = lo if left is None or lo < left else left
        right = hi if right is None or hi > right else right
    if top is None:
        return None
    return (left, top, right - left + 1, bottom - top + 1)


def union_box(a, b):
    """The smallest box holding both, either being ``None``."""
    if a is None:
        return b
    if b is None:
        return a
    x0 = min(a[0], b[0])
    y0 = min(a[1], b[1])
    x1 = max(a[0] + a[2], b[0] + b[2])
    y1 = max(a[1] + a[3], b[1] + b[3])
    return (x0, y0, x1 - x0, y1 - y0)


def scale_box(box, source_w: int, source_h: int, plane_w: int, plane_h: int):
    """A box in source pixels → the same box in snapshot pixels, or ``None``
    when either size is unknown."""
    if box is None or source_w <= 0 or source_h <= 0 \
            or plane_w <= 0 or plane_h <= 0:
        return None
    sx = plane_w / float(source_w)
    sy = plane_h / float(source_h)
    x, y, w, h = box
    x0 = int(round(x * sx))
    y0 = int(round(y * sy))
    x1 = int(round((x + w) * sx))
    y1 = int(round((y + h) * sy))
    x0 = max(0, min(plane_w - 1, x0))
    y0 = max(0, min(plane_h - 1, y0))
    x1 = max(x0 + 1, min(plane_w, x1))
    y1 = max(y0 + 1, min(plane_h, y1))
    return (x0, y0, x1 - x0, y1 - y0)


# ---------------------------------------------------------------- readings

@dataclass(frozen=True)
class EdgeReading:
    """One frame's answer, and everything it was decided from.

    ``edges`` maps each of ``EDGE_NAMES`` to the share of that edge's ring
    pixels that were black; ``failed`` names the required edges that were not.
    ``ink`` is the share of interior pixels above ``END_ROLL_INK_LEVEL``.
    """

    verdict: str
    edges: dict
    failed: tuple
    ink: float
    floor: int
    box: tuple

    def is_roll(self) -> bool:
        return self.verdict == VERDICT_ROLL


def _ring_share(plane: LumaPlane, x0: int, y0: int, x1: int, y1: int,
                cut: int) -> float:
    """Share of pixels in ``[x0, x1) × [y0, y1)`` at or below ``cut``."""
    total = black = 0
    for y in range(y0, y1):
        row = plane.rows[y]
        for x in range(x0, x1):
            total += 1
            if row[x] <= cut:
                black += 1
    return black / float(total) if total else 0.0


def read_edges(plane: LumaPlane, box) -> EdgeReading:
    """Judge one frame's border inside ``box`` — ``(x, y, w, h)`` in the
    plane's own pixels, the whole plane when ``None``."""
    if box is None:
        box = (0, 0, plane.width, plane.height)
    bx, by, bw, bh = box
    floor = frame_floor(plane)
    cut = floor + END_ROLL_BLACK_MAX
    ring_w = max(1, int(round(bw * END_ROLL_RING)))
    ring_h = max(1, int(round(bh * END_ROLL_RING)))
    inset = END_ROLL_RING_INSET
    # A picture too small for an inset ring is judged on what it has.
    if bw <= 2 * (inset + ring_w) + 2 or bh <= 2 * (inset + ring_h) + 2:
        inset = 0
    x0, y0 = bx + inset, by + inset
    x1, y1 = bx + bw - inset, by + bh - inset
    edges = {
        "top": _ring_share(plane, x0, y0, x1, y0 + ring_h, cut),
        "bottom": _ring_share(plane, x0, y1 - ring_h, x1, y1, cut),
        "left": _ring_share(plane, x0, y0, x0 + ring_w, y1, cut),
        "right": _ring_share(plane, x1 - ring_w, y0, x1, y1, cut),
    }
    failed = tuple(name for name in EDGES_REQUIRED
                   if edges[name] < END_ROLL_EDGE_SHARE)
    # The interior: inside the ring on all four sides.
    ix0, iy0 = x0 + ring_w, y0 + ring_h
    ix1, iy1 = x1 - ring_w, y1 - ring_h
    inked = total = 0
    for y in range(iy0, max(iy0, iy1)):
        row = plane.rows[y]
        for x in range(ix0, max(ix0, ix1)):
            total += 1
            if row[x] > END_ROLL_INK_LEVEL:
                inked += 1
    ink = inked / float(total) if total else 0.0
    if ink < END_ROLL_INK_MIN:
        # No type in the middle.  With the required border black too this is
        # a blank frame — the fade, the gap between cards, a snapshot that
        # came back empty — and blank is neutral.  A dim interior that is
        # not dark, with light reaching the ring, is a film frame.
        verdict = VERDICT_BLANK if not failed else VERDICT_FILM
    elif not failed:
        verdict = VERDICT_ROLL
    else:
        verdict = VERDICT_FILM
    return EdgeReading(verdict, edges, failed, ink, floor, tuple(box))


# ---------------------------------------------------------------- the watch

@dataclass
class _Run:
    start_s: float
    roll: int = 0
    fail: int = 0


class EndRollWatch:
    """The per-entry state: the window, the picture box, the run, the answer.

    One instance per ``PlayerPage``, ``reset`` at every ``_start_entry`` —
    an episode step is a new file with its own tail.  ``observe`` is the
    only way in and ``detected`` the only thing out; the readings are kept
    (the last ``KEEP_READINGS``) for a person debugging a miss.
    """

    KEEP_READINGS = 120

    def __init__(self):
        self.reset(0.0)

    def reset(self, duration_s: float, picture_rect=None,
              source_w: int = 0, source_h: int = 0) -> None:
        """A new entry.  ``picture_rect`` is ``crop.json``'s answer in SOURCE
        pixels (``None`` for none, or for "the whole frame is picture") with
        the source's frame size beside it; it is scaled when the first
        frame's size is known."""
        self.duration_s = max(0.0, float(duration_s or 0.0))
        self._seed_rect = tuple(picture_rect) if picture_rect else None
        self._source_w = int(source_w or 0)
        self._source_h = int(source_h or 0)
        self._box = None
        self._seeded = False
        self._run = None
        self._last_pos = None
        self.detected = False
        self.readings = []
        self.samples = 0

    # ------------------------------------------------------------ the window
    def window_start_s(self) -> float:
        """Where sampling begins; the whole file when its length is unknown,
        because a file libVLC cannot measure still has credits."""
        if self.duration_s <= 0:
            return 0.0
        return self.duration_s * (1.0 - END_ROLL_WINDOW)

    def in_window(self, position_s: float) -> bool:
        return float(position_s) >= self.window_start_s()

    def picture_box(self):
        return self._box

    # ------------------------------------------------------------- the frame
    def observe(self, position_s: float, plane: LumaPlane) -> bool:
        """One sample.  Returns ``True`` on the sample that first calls the
        roll — once only, so the caller can react exactly once."""
        if self.detected or plane is None or plane.width <= 0:
            return False
        position_s = float(position_s)
        if not self.in_window(position_s):
            self._last_pos = position_s
            return False
        if self._last_pos is not None:
            gap = position_s - self._last_pos
            if gap < 0 or gap > END_ROLL_SEEK_GAP_S:
                self._run = None
        self._last_pos = position_s
        self.samples += 1

        if not self._seeded:
            self._box = scale_box(self._seed_rect, self._source_w,
                                  self._source_h, plane.width, plane.height)
            self._seeded = True
        cut = frame_floor(plane) + END_ROLL_BLACK_MAX
        self._box = union_box(self._box, ink_box(plane, cut))
        if self._box is None:
            # Nothing brighter than black anywhere, and no seed: there is no
            # picture to find a border of yet.
            reading = EdgeReading(VERDICT_BLANK, {}, (), 0.0,
                                  frame_floor(plane),
                                  (0, 0, plane.width, plane.height))
            self._keep(reading)
            return False
        reading = read_edges(plane, self._box)
        self._keep(reading)

        if reading.verdict == VERDICT_BLANK:
            return False
        if reading.verdict == VERDICT_ROLL:
            if self._run is None:
                self._run = _Run(position_s)
            self._run.roll += 1
        else:
            if self._run is not None:
                self._run.fail += 1
                counted = self._run.roll + self._run.fail
                if self._run.fail >= 2 and \
                        self._run.fail > END_ROLL_RUN_SLACK * counted:
                    self._run = None
        run = self._run
        if run is not None and run.roll >= END_ROLL_HOLD_MIN_SAMPLES \
                and position_s - run.start_s >= END_ROLL_HOLD_S:
            self.detected = True
            return True
        return False

    def run_length_s(self) -> float:
        """How long the current run has held, for a readout or a test."""
        if self._run is None or self._last_pos is None:
            return 0.0
        return max(0.0, self._last_pos - self._run.start_s)

    def _keep(self, reading: EdgeReading) -> None:
        self.readings.append(reading)
        if len(self.readings) > self.KEEP_READINGS:
            del self.readings[:len(self.readings) - self.KEEP_READINGS]
