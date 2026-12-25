"""`I can't choose` — the picker.  ``LAYOUT.md`` §21.

One control on Explore that ends the browsing: you press it when you cannot
choose, and it hands you a single title.  **It never edits anything** — no
watchlist writes, no log writes, no profile writes.  It builds a
``LibraryQuery`` and reads.

**Not ``Picker``, and not ``PICK_*``.**  §16 already spends "picker" on the Top
4 picker, in fourteen places, and ``Top4Picker`` → ``Top4Screen`` was corrected
for exactly this reason.  ``<Verb>Popup`` is what the modal surfaces are called.
This is the app's **sixth** — after ``ConfirmPanel``, ``LogEntryPopup``,
``ModifyPopup``, ``SeeAllPopup`` and ``WatchlistAddPopup``.

**The load-bearing decision is that this is a device face and not a page.**
The design went through seven forms before this one and six of them were the
same mistake — a band of chrome above a band of content, 1186–1216 wide and
300–690 tall.  An instrument's controls are small and its readout is large, and
all six had that backwards.  At rest the face is ``CHOOSE_W`` × ``CHOOSE_H`` =
1280 × 120, an edge rather than a panel, and it *opens* to 382 only when it has
an answer.  If a later revision starts making it taller at rest, it is turning
back into a page.

Three consequences, each of which replaces a device that was tried and failed:

* **The length control and the count picture are the same pixels.**  Not three
  buttons plus a number — a histogram of the library's own runtimes with a
  detented bracket on it.  See :class:`RuntimeComb`.
* **Every switch prints what it costs before you throw it.**  Not a caption
  explaining that a flag is currently inert — a signed figure under each
  switch.  See :class:`SwitchSlot` and ``_recount``.
* **The answer arrives on the scale, not beside it.**  The playhead seats on
  the bin holding the chosen film's runtime and the picture opens under that
  tick.  See ``_sweep``.

The sweep's timings are **behaviour and not theme** — §18.8 settled that, the
way ``PROSE_COMMIT_MS`` did in §19 — so they are the module constants below and
not ``theme.py`` tokens.
"""

from __future__ import annotations

import math
from dataclasses import replace

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from . import theme
from .library import LibraryQuery
from .wash import paint_wash
from .widgets import (FacetButton, TextAction, draw_text, hexagon, panel,
                      text_width)

# --------------------------------------------------------------- behaviour
#: How long the playhead takes to seat.  §21.5.
SWEEP_MS = 2200
#: Frames.  60 Hz is what the animation is designed at; the maths is a function
#: of ``p`` in 0..1, so a slower machine drops frames rather than slowing down.
SWEEP_TICK_MS = 16
#: Cycles across the bracketed range.  3.0 is what gives six direction changes.
SWEEP_CYCLES = 3.0
#: The exponent that slows the first swing enough to read.
SWEEP_EASE = 1.8
#: How fast the envelope collapses onto the target.
SWEEP_DECAY = 1.4
#: §21.13's no-repeat ring, kept: a small shelf would otherwise hand you the
#: same film twice in four presses.  **An exclusion and not a seed** — the
#: household asked for random and still gets random.
NO_REPEAT = 10

#: The two scales, by ``media_kind``.  §21.13 called TV "the largest unanswered
#: question in the section" and Ian answered it 2026-08-25: **its own scale.**
#:
#: ``runtime_min`` holds the *episode* length for a series, so on the movie comb
#: a TV library is a spike under thirty minutes and all three detents are
#: meaningless — measured, 141 of 148 owned series read "under 100".  The TV
#: scale is the same fifty-six ticks over the range episodes actually occupy,
#: and **the detents relabel with it**, which is the half that makes the comb
#: keep meaning what it says: this is how long one sitting is.
#:
#: **Detents are ``(label, lo, hi)`` in MINUTES and not in bin indices**, and
#: that is the correction worth writing down.  Written in bins they were off by
#: a tick: `Under 100` as bins 0–21 is minutes 36–101, because a 3-minute tick
#: cannot land on 100.  The query is built from these minutes and is exact; the
#: bracket DRAWN on the comb is those minutes rounded to whole ticks, which is
#: a drawing at tick resolution and is what a tick resolution means.  The other
#: way round — an exact drawing over an approximate query — is a bracket that
#: says one thing and counts another.
SCALES = {
    "movie": {
        "lo": theme.COMB_LO, "bin": theme.COMB_BIN,
        # Where the library's own median actually falls: measured, 101, and the
        # three bands hold 1,902 / 1,749 / 492.
        "detents": (("Under 100", None, 100), ("100 to 130", 100, 130),
                    ("Over 130", 130, None)),
    },
    "tv": {
        "lo": theme.COMB_TV_LO, "bin": theme.COMB_TV_BIN,
        # The sitcom/drama boundary and the drama/feature one, which is what an
        # episode library clusters at — measured, the three tallest ticks on
        # this library sit at 22, 24 and 44 minutes, and the median is 44.
        "detents": (("Under 30", None, 30), ("30 to 50", 30, 50),
                    ("Over 50", 50, None)),
    },
}


def scale_for(media_kind: str) -> dict:
    return SCALES.get(media_kind) or SCALES["movie"]


def bin_of(minutes, scale: dict) -> int:
    """A runtime to its tick, clamping both ends.

    **The last bin holds everything past the top and the first holds everything
    below it**, and both are deliberate: §21.2 says a bin that silently swallows
    a tail is the failure §9.7 and §20 both keep finding, so the drawing labels
    the last tick ``204+`` and this is what makes that label true.  Measured,
    fourteen owned movies land there and nine fall below 36.

    ``None`` for a title with no runtime — it is on no tick, which is the whole
    of §21.2's second hole and is why ``runtime_histogram`` returns the count of
    them separately.
    """
    if minutes is None:
        return None
    index = int((float(minutes) - scale["lo"]) // scale["bin"])
    return max(0, min(theme.COMB_BINS - 1, index))


def bin_minutes(index: int, scale: dict) -> int:
    return int(round(scale["lo"] + index * scale["bin"]))


def scale_ends(scale: dict) -> tuple:
    """``("36", "204+")`` — the two numbers printed at the comb's ends.

    **§21.2 requires the second one and nothing was drawing it.**  The last bin
    holds everything past the top of the scale, and a bin that silently
    swallows a tail is the failure §9.7 and §20 both keep finding; the clamp in
    ``bin_of`` is what makes the label true, and the label is what makes the
    clamp visible.  Measured, fourteen owned movies land in it.
    """
    top = int(round(scale["lo"] + scale["bin"] * theme.COMB_BINS))
    return "%d" % int(round(scale["lo"])), "%d+" % top


# =============================================================== the comb

class RuntimeComb(QWidget):
    """The scale, the histogram on it, the bracket, and the playhead.

    **A page's own controls live with the page** (§16.0), and nothing else in
    the app will ever want this — so it is here rather than in ``widgets.py``.

    The bracket *detents*: it rests only at one of :data:`SCALES`' three cuts,
    or open across the whole scale.  Clicking a region takes it; clicking the
    active region releases it to open, **which is the same gesture that clears
    a Filter dimension** (§9.4) and is why there is no fourth "any length"
    region to click.

    **Arming a switch redraws the comb.**  ``4K only`` does not shrink a
    number, it empties the scale from 4,143 ticks to 235, and at that density
    the survivors are individually countable.  That collapse is the thing four
    earlier revisions animated a numeral for.
    """

    bracket_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(theme.COMB_W, theme.COMB_H)
        self.setCursor(Qt.PointingHandCursor)
        self._scale = SCALES["movie"]
        self._heights = (0,) * theme.COMB_BINS
        self._peak = 0
        self._detent = -1               # -1 is open across the whole scale
        self._playhead = -1             # -1 is not seated

    # ------------------------------------------------------------------ data
    def set_scale(self, scale: dict):
        self._scale = scale
        self.update()

    def set_heights(self, heights):
        self._heights = tuple(heights)
        self._peak = max(self._heights) if self._heights else 0
        self.update()

    def detent(self) -> int:
        return self._detent

    def set_detent(self, index: int):
        index = int(index)
        if index < 0 or index >= len(self._scale["detents"]):
            index = -1
        if index != self._detent:
            self._detent = index
            self._playhead = -1
            self.update()
            self.bracket_changed.emit()

    def detent_bins(self, index: int) -> tuple:
        """One detent's ``(lo_bin, hi_bin)`` — the DRAWN range, in whole ticks.

        Rounded from the detent's minutes, because a 3-minute tick cannot land
        on 100 (see :data:`SCALES`).  **One function, used by both the bracket
        and the hit test**, so the region you click and the region that lights
        up cannot be a tick apart — which they were when each computed its own.
        """
        _label, lo, hi = self._scale["detents"][index]
        lo_bin = 0 if lo is None else bin_of(lo, self._scale)
        hi_bin = (theme.COMB_BINS - 1 if hi is None
                  else max(lo_bin, bin_of(hi, self._scale) - 1))
        return lo_bin, hi_bin

    def bracket(self) -> tuple:
        """``(lo_bin, hi_bin)`` — what the drawing brackets, or the whole scale.

        The query is built from ``bracket_minutes`` and is exact; this is the
        picture of it.
        """
        if self._detent < 0:
            return 0, theme.COMB_BINS - 1
        return self.detent_bins(self._detent)

    def bracket_minutes(self) -> tuple:
        """``(lo, hi)`` in minutes, half-open, ``None`` at either open end.

        What the query is built from, and **exact**.  ``None`` rather than a
        large number at the top, for ``_band_bounds``' reason: a made-up
        ceiling is a silent cap the day somebody owns a longer cut.
        """
        if self._detent < 0:
            return None, None
        _label, lo, hi = self._scale["detents"][self._detent]
        return lo, hi

    def set_playhead(self, index: int):
        if index != self._playhead:
            self._playhead = int(index)
            self.update()

    def playhead(self) -> int:
        return self._playhead

    # ------------------------------------------------------------- the mouse
    def _region_at(self, x: float) -> int:
        index = max(0, min(theme.COMB_BINS - 1, int(x // theme.COMB_PITCH)))
        for i in range(len(self._scale["detents"])):
            lo, hi = self.detent_bins(i)
            if lo <= index <= hi:
                return i
        return -1

    def mousePressEvent(self, event):
        region = self._region_at(event.position().x())
        # Clicking the active region releases it — §9.4's gesture, once.
        self.set_detent(-1 if region == self._detent else region)
        event.accept()

    # ------------------------------------------------------------- the paint
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        lo, hi = self.bracket()
        base = float(self.height())
        for i, n in enumerate(self._heights):
            x = i * theme.COMB_PITCH
            inside = lo <= i <= hi
            # A bin with titles in it never draws as nothing: one pixel is the
            # floor, so "there is something here" and "there is nothing here"
            # stay different pictures at any density.  This is the same rule
            # the six-title rail floor is: a control that has an answer must
            # not look like one that failed.
            h = 0.0
            if n and self._peak:
                h = max(1.0, base * (float(n) / float(self._peak)))
            if h <= 0:
                continue
            p.fillRect(QRectF(x, base - h, theme.COMB_TICK_W, h),
                       QColor(theme.ACCENT_BASE if inside
                              else theme.TEXT_TERTIARY))
        # The bracket is drawn as what is NOT in it, so an open bracket has no
        # marks at all and a detented one reads as a cut rather than as a box.
        if self._detent >= 0:
            p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
            for edge in (lo * theme.COMB_PITCH,
                         (hi + 1) * theme.COMB_PITCH - 1):
                p.drawLine(QPointF(edge, 0), QPointF(edge, base))
        if self._playhead >= 0:
            x = self._playhead * theme.COMB_PITCH + theme.COMB_TICK_W / 2.0
            p.setPen(QPen(QColor(theme.TEXT_PRIMARY), 2))
            p.drawLine(QPointF(x, 0), QPointF(x, base))
        p.end()


# ============================================================== the switches

class SwitchSlot(FacetButton):
    """One 44 × 22 slot with its ends cut at 45°, a micro label over it, and a
    signed cost under it.

    **Under every switch is what arming it removes from the shelf as it
    currently stands**, and that is the whole of §21.3 — it replaces a caption
    that survived six revisions explaining that a flag was currently inert.

    **The figures are marginal, not absolute, and this is the trap.**  An armed
    switch prints ``count(state without it) − count(state as it is)``; an
    unarmed one prints ``count(state as it is) − count(state with it armed)``,
    which is what arming it *would* cost and is the whole point of the number
    being there before you throw it.  §21.3 gives only the first formula, which
    is ``−0`` for every unarmed switch and so describes none of the four on a
    fresh install.  Both are measured against everything **else** currently
    thrown, not against the whole library.
    Arm ``4K only`` first and ``No adult`` correctly falls to −0, because none
    of the 235 4K titles is the adult one.  A builder who computes these
    against the unfiltered library gets numbers that are plausible, stable and
    wrong.  ``ChoosePopup._recount`` is where that is got right.

    **An armed switch worth −0 is drawn at a dimmer accent** — on, and visibly
    doing nothing.  That is §0's *a control that correctly does nothing must
    not look broken*, answered with a gauge instead of a sentence.  Two of the
    four are in that state on a fresh install, and the picker must not look
    broken on a fresh install.

    The ends are cut at 45° because ``TOP4_SLOT_HEX`` and the ``Logged``
    control (§8.11) already notch that way, and §4 allows exactly one rectangle
    in the app — which the tile has.
    """

    def __init__(self, key: str, label: str, parent=None):
        super().__init__(parent)
        self.key = key
        self._label = label
        self._on = False
        self._cost = 0
        self._rescue = False
        self.setCheckable(True)
        self.setAccessibleName(label)
        w, h = theme.CHOOSE_SLOT
        # The widget is the slot PLUS its two labels, and those three are the
        # hit target: the ground beside them is not (``click_shapes``).
        self.setFixedSize(max(w, theme.CHOOSE_SLOT_PITCH - theme.SP_M),
                          theme.T_MICRO.px + theme.SP_XS + h
                          + theme.SP_XS + theme.T_MICRO.px)

    def is_on(self) -> bool:
        return self._on

    def set_on(self, on: bool):
        if self._on != bool(on):
            self._on = bool(on)
            self.setChecked(self._on)
            self.update()

    def set_cost(self, cost: int):
        if self._cost != int(cost):
            self._cost = int(cost)
            self.fit_to_shape()
            self.update()

    def set_rescue(self, on: bool):
        """§21.7 — this switch is what emptied the shelf, and releasing it is
        the way out.  Its figure flips from what it cost to what it gives back
        and the whole slot turns ``DESTRUCTIVE_BASE``."""
        if self._rescue != bool(on):
            self._rescue = bool(on)
            self.fit_to_shape()
            self.update()

    def cost_text(self) -> str:
        return ("+%d" % self._cost) if self._rescue else ("−%d" % self._cost)

    def _slot_rect(self) -> QRectF:
        w, h = theme.CHOOSE_SLOT
        return QRectF((self.width() - w) / 2.0,
                      theme.T_MICRO.px + theme.SP_XS, w, h)

    def click_shapes(self):
        """The notched slot, with its name above and its cost below as drawn."""
        r = self._slot_rect()
        b = theme.BORDER_W                  # drawn on the edge, not inside it

        def words(text, top, bottom):
            w = text_width(text, theme.T_MICRO) + 2 * theme.T_MICRO.tracking
            return QPolygonF(QRectF((self.width() - w) / 2.0, top,
                                    w, bottom - top))
        return (words(self._label, 0, r.top()),
                _notched(r.adjusted(-b, -b, b, b), theme.CHOOSE_SLOT_NOTCH),
                words(self.cost_text(), r.bottom(), self.height()))

    def paint_body(self, p: QPainter):
        r = self._slot_rect()
        if self._rescue:
            tone = theme.DESTRUCTIVE_BASE
        elif self._on and self._cost == 0:
            # On, and visibly doing nothing.  ``TEXT_SECONDARY`` rather than a
            # second accent tint: §2 holds one accent, and a paler blue would
            # read as a disabled control rather than as an inert one.
            tone = theme.TEXT_SECONDARY
        elif self._on:
            tone = theme.ACCENT_BASE
        else:
            tone = theme.LINE_CONTROL
        p.setPen(QPen(QColor(tone if not self._on else theme.SURFACE_PAGE), 0))
        p.setBrush(QBrush(QColor(tone)) if self._on
                   else QBrush(Qt.NoBrush))
        if not self._on:
            p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.drawPolygon(_notched(r, theme.CHOOSE_SLOT_NOTCH))

        draw_text(p, QRectF(0, 0, self.width(), theme.T_MICRO.px + 2),
                  self._label, theme.T_MICRO,
                  theme.TEXT_PRIMARY if self.hot else theme.TEXT_SECONDARY,
                  Qt.AlignHCenter | Qt.AlignTop)
        draw_text(p, QRectF(0, r.bottom() + theme.SP_XS, self.width(),
                            theme.T_MICRO.px + 2),
                  self.cost_text(), theme.T_MICRO,
                  theme.DESTRUCTIVE_BASE if self._rescue else theme.TEXT_TERTIARY,
                  Qt.AlignHCenter | Qt.AlignTop)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        self.paint_body(p)
        p.end()


def _notched(rect: QRectF, notch: float) -> QPolygonF:
    """A rectangle with both **ends** cut at 45° — ``TOP4_SLOT_HEX``'s shape.

    Not ``hexagon()``, which notches from a ratio of the height and is the
    header hexagons' shape; this takes the notch outright so a 44 × 22 slot
    cuts at exactly half its height and reads as one flat-topped facet.
    """
    r = QRectF(rect)
    return QPolygonF([
        QPointF(r.left() + notch, r.top()),
        QPointF(r.right() - notch, r.top()),
        QPointF(r.right(), r.center().y()),
        QPointF(r.right() - notch, r.bottom()),
        QPointF(r.left() + notch, r.bottom()),
        QPointF(r.left(), r.center().y()),
    ])


# =============================================================== the readout

class CountOdometer(QWidget):
    """Five wheels on hairlines inside one chamfered plate.

    ``T_NUMERAL`` 18 and **no new type role** — that role already exists for the
    rank inside a Top 4 triangle.  Leading blanks stay blank rather than
    printing zeros, so the number reads as a quantity rather than as an id.

    **§21.4's "only the digits that changed animate" is NOT built**, and this
    line is here so nobody has to discover that by reading for it: the value is
    assigned and the plate repaints.  The wheels and hairlines are drawn, so
    the readout looks like an odometer standing still; what is missing is the
    roll.  It is a real difference — the animation is what §21.4 says makes it
    read as a readout rather than as a label being replaced.

    At zero the plate goes ``DESTRUCTIVE_BASE`` — §21.7, and the first screen in
    the app that needs an **error role**, which §17.6 has been owed since the
    Log page.  It borrows the destructive primitive under a second name,
    exactly as ``LINE_CONTROL`` / ``SECTION`` / ``TRACK`` do with one tint.
    When the error role lands, this is one of its callers.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(theme.ODO_W, theme.ODO_H)
        self._value = 0

    def value(self) -> int:
        return self._value

    def set_value(self, value: int):
        if self._value != int(value):
            self._value = max(0, int(value))
            self.update()

    def digits(self) -> str:
        """Right-aligned in ``ODO_DIGITS`` cells, blank-padded not zero-padded."""
        text = str(self._value)[-theme.ODO_DIGITS:]
        return text.rjust(theme.ODO_DIGITS)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        empty = self._value == 0
        tone = theme.DESTRUCTIVE_BASE if empty else theme.TEXT_PRIMARY
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.drawPolygon(panel(QRectF(0, 0, self.width(), self.height()),
                            theme.ODO_BEZEL / 2.0))
        text = self.digits()
        for i, ch in enumerate(text):
            x = theme.ODO_BEZEL + i * theme.ODO_CELL
            if i:
                p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), 1))
                p.drawLine(QPointF(x, 6), QPointF(x, self.height() - 6))
            if ch == " ":
                continue
            draw_text(p, QRectF(x, 0, theme.ODO_CELL, self.height()), ch,
                      theme.T_NUMERAL, tone, Qt.AlignCenter)
        p.end()


# =============================================================== the picture

class ResultAperture(QWidget):
    """The one frame the shutter opens on — 448 × 252, exactly 16:9.

    **It is called the aperture and not the gate**, and §16 exists precisely so
    that one word does not mean two things.  This project already spends "gate"
    on the one-data-job-at-a-time interlock: ``library.py``'s *"§11.4.3 gates
    the whole app to one data job at a time"*, Manage Data's *"all four buttons
    share that one gate"*, ``widgets.py``'s *"Gated, not merely un-hovered."*
    That is the software sense and it is load-bearing.  The film sense — the
    aperture where one frame is held flat while the shutter opens — is what
    this is.

    The picture is the title's own wash, for §6's reason: the app ships no
    image assets and every thumbnail in it is generated from one integer.
    """

    play_requested = Signal(str)
    again_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(theme.APERTURE_W, theme.APERTURE_H)
        self._item = None
        self.play = TextAction("Play", self)
        self.again = TextAction("Again", self)
        self.play.clicked.connect(self._on_play)
        self.again.clicked.connect(self.again_requested)
        self._layout()

    def item(self):
        return self._item

    def set_item(self, item):
        self._item = item
        self.update()

    def _on_play(self):
        if self._item is not None:
            self.play_requested.emit(self._item.media_id)

    def _layout(self):
        y = self.height() - theme.SP_ML - self.play.height()
        self.play.move(theme.SP_ML, y)
        self.again.move(self.width() - theme.SP_ML - self.again.width(), y)

    def meta_text(self) -> str:
        """Year, runtime — §21.6's three facts minus the title, which is set
        larger and on its own line above them."""
        if self._item is None:
            return ""
        bits = []
        if self._item.year:
            bits.append(str(self._item.year))
        if self._item.runtime_min:
            bits.append("%d MIN" % self._item.runtime_min)
        return " · ".join(bits)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(0, 0, self.width(), self.height())
        if self._item is None:
            p.fillRect(rect, QColor(theme.SURFACE_CONTROL))
            p.end()
            return
        paint_wash(p, rect, self._item.wash_index)
        p.fillRect(rect, QColor(*theme.CONFIRM_SCRIM))
        draw_text(p, QRectF(theme.SP_ML, theme.SP_ML,
                            self.width() - 2 * theme.SP_ML,
                            theme.T_DISPLAY.px + 4),
                  self._item.title_text, theme.T_DISPLAY, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignTop)
        draw_text(p, QRectF(theme.SP_ML,
                            theme.SP_ML + theme.T_DISPLAY.px + theme.SP_XS,
                            self.width() - 2 * theme.SP_ML,
                            theme.T_MICRO.px + 4),
                  self.meta_text(), theme.T_MICRO, theme.TEXT_SECONDARY,
                  Qt.AlignLeft | Qt.AlignTop)
        p.end()


# ================================================================ the popup

class ChoosePopup(QWidget):
    """The scrim, the face, and the aperture it opens into.

    **The popup writes nothing**, which is the rule every modal surface in this
    app follows.  ``title_chosen(str)`` goes up to ``MainWindow`` — the same
    slot ``SeeAllPopup.title_chosen`` and ``ExplorePage.search_suggestion_chosen``
    reach, and it arrives where they do, which is §9.10's open question and not
    this class's.

    A child of the page and **not a ``Qt.Window``**: a picker cannot be lost
    behind the main window, needs no title bar, and does not outlive the page
    that raised it — which is what makes Windows 6 and 7 real windows and this
    not one.  Escape closes it; the scrim closes it.
    """

    closed = Signal()
    #: **One signal out, and it is the one the other surfaces already use.**
    #: §21.11: ``title_chosen`` goes up to ``MainWindow`` — the same slot
    #: ``SeeAllPopup.title_chosen`` and ``ExplorePage.search_suggestion_chosen``
    #: reach, and it arrives where they do, which is §9.10's open question and
    #: not this class's.  A second ``play_requested`` beside it would be a
    #: second answer to that question invented here.
    title_chosen = Signal(str)

    #: The four slots, in the order §21.3 lists them.  ``scope`` is a **switch
    #: and not a selector**: restricting to the watchlist *is* a subtraction, so
    #: it prints a cost like the other three and the column has one control type
    #: instead of two.
    SWITCHES = (("watchlist", "Watchlist"), ("adult", "No adult"),
                ("logged", "Not logged"), ("only4k", "4K only"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self._library = None
        self._base = LibraryQuery()
        self._media_kind = "movie"
        self._logged_ids = ()
        self._watchlist_ids = ()
        self._recent = []               # the no-repeat ring
        self._open = False

        self.comb = RuntimeComb(self)
        self.comb.move(theme.CHOOSE_PAD, theme.CHOOSE_COMB_Y)
        self.comb.bracket_changed.connect(self._recount)

        self.switches = {}
        for i, (key, label) in enumerate(self.SWITCHES):
            slot = SwitchSlot(key, label, self)
            slot.move(theme.CHOOSE_SWITCH_X + i * theme.CHOOSE_SLOT_PITCH,
                      theme.CHOOSE_COMB_Y - theme.T_MICRO.px - theme.SP_XS)
            slot.clicked.connect(lambda _=False, k=key: self._toggle(k))
            self.switches[key] = slot

        self.odometer = CountOdometer(self)
        self.odometer.move(theme.ODO_X,
                           theme.CHOOSE_COMB_Y + (theme.COMB_H - theme.ODO_H) // 2)

        self.trigger = _Trigger(self)
        self.trigger.move(theme.CHOOSE_TRIGGER_X,
                          theme.CHOOSE_COMB_Y
                          + (theme.COMB_H - theme.CHOOSE_TRIGGER[1]) // 2)
        self.trigger.clicked.connect(self.pull)

        self.aperture = ResultAperture(self)
        self.aperture.again_requested.connect(self.pull)
        self.aperture.play_requested.connect(self.title_chosen)
        self.aperture.hide()

        self._timer = QTimer(self)
        self._timer.setInterval(SWEEP_TICK_MS)
        self._timer.timeout.connect(self._step)
        self._elapsed = 0
        self._target_bin = -1
        self._pending = None
        #: §21.7 — releasing the bracket is the way out of an empty shelf, and
        #: it gives back more than any switch would.  Set here rather than
        #: relied on through ``getattr``, because a widget can paint before its
        #: first ``_recount``.
        self._bracket_rescue = False

        self.hide()

    # ------------------------------------------------------------- the seams
    def set_library(self, library):
        self._library = library

    def set_logged_ids(self, ids):
        self._logged_ids = tuple(ids)

    def set_watchlist_ids(self, ids):
        self._watchlist_ids = tuple(ids)

    def open_on(self, media_kind: str, page_query: LibraryQuery):
        """Raise the picker over the page.

        **It inherits the source and nothing else** — §21.13, settled by Ian
        2026-08-25.  ``media_kind`` and ``tv_category`` travel because the comb
        is meaningless without knowing which scale it is on; the decade, the
        country, the language and the genre do not, because an odometer that
        silently counted a page's four filters is an odometer nobody can
        explain.  Inheriting *none* of it would make the picker ignore the page
        it was raised from, which is the other half of the trade.
        """
        self._media_kind = "tv" if media_kind == "tv" else "movie"
        self._base = LibraryQuery(media_kind=self._media_kind,
                                  tv_category=page_query.tv_category,
                                  hide_adult=False, hide_non4k=False,
                                  hide_logged=False,
                                  tag_adult_yes=page_query.tag_adult_yes,
                                  tag_adult_no=page_query.tag_adult_no)
        self.comb.set_scale(scale_for(self._media_kind))
        self.comb.set_detent(-1)
        self.comb.set_playhead(-1)
        for slot in self.switches.values():
            slot.set_on(False)
            slot.set_rescue(False)
        self._recent = []
        self._close_aperture()
        self._recount()
        # **The comb has to be filled HERE and not only on a toggle.**  Without
        # this the picker opened on a blank 448 × 44 rectangle and the
        # histogram appeared only once you armed something — and reopening on
        # TV kept the movie shelf's bars under TV's detent labels.
        self._refresh_comb()

    # ------------------------------------------------------------ the query
    def query(self, without: str | None = None) -> LibraryQuery:
        """The shelf as it currently stands, optionally with one switch released.

        ``without`` is the whole of §21.3's marginal arithmetic: a cost figure
        is ``count(query(without=key)) − count(query())``, so it is measured
        against everything *else* currently thrown rather than against the
        unfiltered library.
        """
        return self._shelf({key: slot.is_on() and key != without
                            for key, slot in self.switches.items()},
                           *self.comb.bracket_minutes())

    def _shelf(self, on: dict, lo, hi) -> LibraryQuery:
        """One state of the four switches and the bracket, as a query.

        **``only_ids`` is how scope reaches the library, and it is why
        ``Watchlist`` can print a cost like the other three.**  §21.3 makes
        scope a switch and not a selector: restricting to the watchlist *is* a
        subtraction, so the column has one control type instead of two.

        It also settles §21.13's "watchlist scope on an unowned title" in the
        direction the default takes: the ids are matched against
        ``matched_title``, which only knows what you own, so an unowned
        watchlist entry simply does not appear.  That is the honest answer —
        both the length and the 4K conditions come from that table and would be
        lies about a title the library has never seen.
        """
        return replace(
            self._base,
            hide_adult=on["adult"],
            hide_non4k=on["only4k"],
            hide_logged=on["logged"],
            logged_ids=self._logged_ids if on["logged"] else (),
            # **The bool and the ids are separate, and that is not
            # redundancy.**  `only_ids=()` with no flag means *no scope*; with
            # the flag it means *scoped to a list that is empty*, which is a
            # shelf of nothing.  Collapsed onto one field, arming `Watchlist`
            # on a fresh account left the odometer at the whole library and the
            # cost at −0 — a control reading as armed while doing nothing, and
            # a trigger then handing back a title that is not on the watchlist.
            # It is `hide_logged`/`logged_ids`' argument, one field along.
            scope_only=on["watchlist"],
            only_ids=self._watchlist_ids,
            runtime_band=_band_for(lo, hi))

    # ------------------------------------------------------------ the counts
    def _recount(self):
        """One count for the odometer and one per switch — §21.13's first trap.

        **Five ``count()`` calls per state change**, and §20.6 measures
        ``count(Drama)`` at 6.9 ms, so this is roughly 35 ms per click before
        anything is drawn.  §21.13 says measure before designing around it, and
        the measurement says it is fine: the four cost queries differ from the
        odometer's by exactly one clause and hit the same indices.  If it ever
        stops being fine, ``option_scope()`` already turns ``LibraryQuery``
        equality on, so a cache keyed by the query object is the first thing to
        try.
        """
        if self._library is None:
            return
        total = self._count(self.query())
        self.odometer.set_value(total)
        costs = {}
        for key, slot in self.switches.items():
            if not slot.is_on():
                # An unarmed switch prints what arming it WOULD cost, which is
                # the whole point of the figure being there before you throw it.
                costs[key] = max(0, total - self._count(self._armed(key)))
            else:
                costs[key] = max(0, self._count(self.query(without=key)) - total)
            slot.set_cost(costs[key])
        self._mark_rescue(total, costs)

    def _armed(self, key: str) -> LibraryQuery:
        lo, hi = self.comb.bracket_minutes()
        on = {k: (s.is_on() or k == key) for k, s in self.switches.items()}
        return self._shelf(on, lo, hi)

    def _count(self, query: LibraryQuery) -> int:
        if self._library is None:
            return 0
        return self._library.count(query)

    def _mark_rescue(self, total: int, costs: dict):
        """§21.7 — at zero, whatever emptied the shelf turns destructive.

        **It points at whichever release leaves the larger set**, because a
        rescue that hands back one title is not a rescue.  There is no sentence
        anywhere in this state: the machine points and the number says how much.

        The bracket is a candidate release as much as a switch is, and it wins
        when releasing it gives back more — which on a 4K-only shelf it usually
        does.  ``_bracket_rescue`` is what the comb draws when it does.
        """
        best_key, best_gain = "", 0
        if total == 0:
            for key, slot in self.switches.items():
                if slot.is_on() and costs.get(key, 0) > best_gain:
                    best_key, best_gain = key, costs[key]
            if self.comb.detent() >= 0:
                gain = self._count(self._bracket_open()) - total
                if gain > best_gain:
                    best_key, best_gain = "", gain
        for key, slot in self.switches.items():
            slot.set_rescue(bool(best_key) and key == best_key)
            if key == best_key:
                slot.set_cost(best_gain)
        self._bracket_rescue = total == 0 and not best_key and best_gain > 0
        self.update()

    def _bracket_open(self) -> LibraryQuery:
        on = {k: s.is_on() for k, s in self.switches.items()}
        return self._shelf(on, None, None)

    # ------------------------------------------------------------- the input
    def _toggle(self, key: str):
        slot = self.switches[key]
        slot.set_on(not slot.is_on())
        self._close_aperture()
        self.comb.set_playhead(-1)
        self._recount()
        self._refresh_comb()

    def _refresh_comb(self):
        if self._library is None:
            return
        scale = scale_for(self._media_kind)
        # **The comb is drawn from the shelf with the bracket OPEN**, and that
        # is not a shortcut.  Drawing it bracketed would empty every tick
        # outside the bracket, which is the picture the bracket is drawn ON —
        # the histogram is what makes the three cuts explicable, and a
        # histogram that vanished when you used it would explain nothing.
        heights, _null = self._library.runtime_histogram(
            self._bracket_open(), scale["lo"], scale["bin"], theme.COMB_BINS)
        self.comb.set_heights(heights)

    # ---------------------------------------------------------------- the pull
    def pull(self):
        """Choose, then animate to it — §21.5.

        **The result is chosen the instant the trigger is pressed and the
        playhead is animated TO it.**  Unchanged through all seven studies and
        the one mechanical decision not to trade: a dropped frame cannot change
        what you watch.
        """
        if self._library is None:
            return
        item = self._library.one_at_random(self.query(), self._recent)
        if item is None and self._recent:
            # The ring is an exclusion, not a filter: a shelf smaller than the
            # ring must still answer.  Retrying without it is what keeps
            # "random with no immediate repeats" from becoming "empty".
            item = self._library.one_at_random(self.query())
        if item is None:
            self._close_aperture()
            self.comb.set_playhead(-1)
            return
        self._remember(item.media_id)
        scale = scale_for(self._media_kind)
        lo, hi = self.comb.bracket()
        target = bin_of(item.runtime_min, scale)
        if target is None:
            # §21.2's eleven: a title with no runtime is on no tick.  It can
            # only arrive here with the bracket open, because a band excludes
            # NULLs explicitly — so the playhead seats in the middle and says
            # nothing rather than pretending to a minute count.
            target = (lo + hi) // 2
        self._target_bin = max(lo, min(hi, target))
        self._pending = item
        if _reduced_motion():
            # §21.5: the same event, arrived at instantly — which is only
            # possible because the motion is a transition between two states
            # rather than a performance laid over one.
            self._seat()
            return
        self._elapsed = 0
        self._timer.start()

    def _remember(self, media_id: str):
        self._recent = ([m for m in self._recent if m != media_id]
                        + [media_id])[-NO_REPEAT:]

    def _step(self):
        self._elapsed += SWEEP_TICK_MS
        p = min(1.0, self._elapsed / float(SWEEP_MS))
        self.comb.set_playhead(sweep_bin(p, self.comb.bracket(),
                                         self._target_bin))
        if p >= 1.0:
            self._timer.stop()
            self._seat()

    def _seat(self):
        if self._pending is None:
            # Nothing to seat on.  Reachable only if the shelf changed
            # underneath a running sweep, and ``_close_aperture`` now stops the
            # timer — but a guard here is one line and an aperture opened on
            # None is a control that lies.
            return
        self.comb.set_playhead(self._target_bin)
        self.aperture.set_item(self._pending)
        self._open_aperture()

    # ------------------------------------------------------------ the opening
    def is_open(self) -> bool:
        return self._open

    def _open_aperture(self):
        self._open = True
        self.aperture.show()
        self._layout()
        self.update()

    def _close_aperture(self):
        # **The timer first.**  Closing without stopping it left ``_step``
        # running against a cleared ``_pending``, and 2.2 s later ``_seat``
        # opened the aperture on ``None`` — a grey panel with a live *Play*
        # that emitted nothing and an *Again* that fired another pull.
        self._timer.stop()
        self._open = False
        self._pending = None
        self._target_bin = -1
        self.aperture.set_item(None)
        self.aperture.hide()
        self._layout()
        self.update()

    def face_rect(self) -> QRectF:
        """Where the face sits — **and it is the same rectangle open or shut.**

        §21.6: *the face does not move when it opens; only the aperture's
        height changes.*  Centring on whichever height was current moved the
        face up 131 px on every pull and back down on every close, and because
        ``_layout`` ran only on open, every control then sat 131 px off the
        painted face for the rest of the session.  Centring on the OPEN height
        always is what makes the sentence true: at rest the face is a little
        above centre, and the aperture grows into the space already reserved
        below it.
        """
        x = (self.width() - theme.CHOOSE_W) / 2.0
        y = (self.height() - theme.CHOOSE_OPEN_H) / 2.0
        return QRectF(x, y, theme.CHOOSE_W, theme.CHOOSE_H)

    def _layout(self):
        face = self.face_rect()
        self.comb.move(int(face.left()) + theme.CHOOSE_PAD,
                       int(face.top()) + theme.CHOOSE_COMB_Y)
        for i, (key, _label) in enumerate(self.SWITCHES):
            self.switches[key].move(
                int(face.left()) + theme.CHOOSE_SWITCH_X
                + i * theme.CHOOSE_SLOT_PITCH,
                int(face.top()) + theme.CHOOSE_COMB_Y
                - theme.T_MICRO.px - theme.SP_XS)
        self.odometer.move(
            int(face.left()) + theme.ODO_X,
            int(face.top()) + theme.CHOOSE_COMB_Y
            + (theme.COMB_H - theme.ODO_H) // 2)
        self.trigger.move(
            int(face.left()) + theme.CHOOSE_TRIGGER_X,
            int(face.top()) + theme.CHOOSE_COMB_Y
            + (theme.COMB_H - theme.CHOOSE_TRIGGER[1]) // 2)
        # **The aperture is the same width as the comb and sits under it**, so
        # the tick the playhead seated on stands directly over its own picture.
        # ``theme`` asserts the width; this is the position that spends it.
        self.aperture.move(int(face.left()) + theme.CHOOSE_PAD,
                           int(face.bottom()) + theme.SP_SM)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout()

    # ------------------------------------------------------------- the events
    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.closed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        """The scrim closes it — **and beside the picture IS scrim.**

        The first version blocked the full 1280 width for the whole open
        height, so a click level with the aperture but 500 px to the right of
        it looked like bare scrim and did nothing.  The dismissible area is the
        face, plus the aperture's own rectangle, and nothing between them.
        """
        point = event.position()
        if self.face_rect().contains(point):
            event.accept()
            return
        if self._open and self.aperture.geometry().contains(point.toPoint()):
            event.accept()
            return
        self.closed.emit()
        event.accept()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(*theme.CONFIRM_SCRIM))
        face = self.face_rect()
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.drawPolygon(panel(face))
        # **The scale's own row, UNDER the comb** — the two ends and the
        # bracket's label between them.  It used to sit above the comb, on the
        # switch micro-labels' baseline, which put a caption for one control on
        # another control's line.
        #
        # The right-hand end is §21.2's `204+`, and drawing it is what makes
        # the last bin's clamp honest: the bin holds everything past the top of
        # the scale, and until this line nothing on screen said so.
        scale = scale_for(self._media_kind)
        index = self.comb.detent()
        label = "Any length" if index < 0 else scale["detents"][index][0]
        low, high = scale_ends(scale)
        row = QRectF(face.left() + theme.CHOOSE_PAD,
                     face.top() + theme.CHOOSE_SCALE_Y,
                     theme.COMB_W, theme.T_MICRO.px + 2)
        draw_text(p, row, low, theme.T_MICRO, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignTop)
        draw_text(p, row, high, theme.T_MICRO, theme.TEXT_TERTIARY,
                  Qt.AlignRight | Qt.AlignTop)
        # The bracket's own label takes the destructive tone when releasing the
        # bracket is the way out of an empty shelf (§21.7).  **The comb is what
        # you click to release it** — clicking the active region clears it,
        # which is §9.4's gesture — so this is a mark and not a control, and
        # the thing it marks is directly above it.
        draw_text(p, row, label, theme.T_MICRO,
                  theme.DESTRUCTIVE_BASE if self._bracket_rescue
                  else theme.TEXT_SECONDARY,
                  Qt.AlignHCenter | Qt.AlignTop)
        p.end()


class _Trigger(FacetButton):
    """The pull.  A hexagon, filled, and **label-only**.

    No glyph, for the reason the Explore tab's ``compass`` was deleted: there
    are six glyphs, none of them means "pick", and inventing a seventh to fill
    a pill is how a set of six that all do work becomes a set of seven that do
    not.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(*theme.CHOOSE_TRIGGER)
        self.setAccessibleName("Choose")

    def click_shapes(self):
        # Out to the border's outer edge: this one is drawn without an inset.
        return (hexagon(QRectF(self.rect()), inset=-theme.BORDER_W),)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(0, 0, self.width(), self.height())
        if self.isDown():
            r = r.adjusted(0, theme.PRESSED_INSET, 0, theme.PRESSED_INSET)
        p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
        p.setPen(QPen(QColor(theme.TEXT_ON_ACCENT if self.hot
                             else theme.ACCENT_BASE), theme.BORDER_W))
        p.drawPolygon(hexagon(r))
        draw_text(p, r, "CHOOSE", theme.T_BUTTON, theme.TEXT_ON_ACCENT,
                  Qt.AlignCenter)
        p.end()


# ================================================================= the maths

def sweep_bin(p: float, bracket: tuple, target: int) -> int:
    """§21.5's damped oscillation, snapped to a bin.

    **A needle, not a chase.**  The first version ran the playhead one way and
    stopped, and it read as a loading bar.  This sweeps end to end across the
    bracketed range with six direction changes, each swing shorter and slower,
    seating on the target.

    **Snapped to the bin, so it steps rather than slides** — a needle that
    seats in detents, not a slider.

    **Nothing here is a wheel.**  §4 forbids curves everywhere — shapes,
    glyphs, all eight §6 motifs — and a spinning reel is a wheel with a coat
    on.  A playhead running a scale and seating is the same feeling in straight
    lines, and it is a more accurate picture of what the machine did: it
    searched a range and stopped inside it.
    """
    lo, hi = bracket
    centre = (lo + hi) / 2.0
    half_span = (hi - lo) / 2.0
    c = centre + (target - centre) * (1 - (1 - p) ** 3)
    a = half_span * (1 - p) ** SWEEP_DECAY
    x = c + a * math.cos(2 * math.pi * SWEEP_CYCLES * (1 - (1 - p) ** SWEEP_EASE))
    return int(max(lo, min(hi, round(x))))


def _band_for(lo, hi):
    """A bracket in minutes to the ``LibraryQuery.runtime_band`` key that
    matches it, or a synthetic one when it matches none.

    **The picker's three detents are NOT Filter's four bands**, and pretending
    otherwise is the trap this function exists to avoid: Filter cuts at 90 /
    120 / 150 and the comb detents at 100 / 130, because the two answer
    different questions — a filter partitions the axis and a detent is where
    the library's own median actually falls.  So the picker builds its bounds
    directly rather than borrowing a key.
    """
    return _Band(lo, hi) if (lo is not None or hi is not None) else None


class _Band(str):
    """A ``runtime_band`` value carrying its own bounds.

    ``LibraryQuery.runtime_band`` is documented as one of ``RUNTIME_BANDS``'
    keys, and ``_band_bounds`` answers ``(None, None)`` for anything else — so
    a picker detent handed in as a bare string would silently apply **no**
    length restriction at all, which is the most deceptive failure this popup
    could have: an odometer counting the whole library while the bracket says
    *Under 100*.

    A ``str`` subclass rather than a new field on the frozen dataclass, so it
    is hashable, compares by value (``LibraryQuery`` equality survives, which
    ``option_scope`` turns on), and reads as its own label anywhere it is
    printed.  ``library._band_bounds`` checks for it before consulting the
    table.
    """

    def __new__(cls, lo, hi):
        text = "%s_%s" % ("" if lo is None else lo, "" if hi is None else hi)
        self = super().__new__(cls, "comb_" + text)
        self.lo, self.hi = lo, hi
        return self

    def __getnewargs__(self):
        """So ``copy.deepcopy`` and ``pickle`` can rebuild it.

        Without this both raise ``TypeError: __new__() missing 1 required
        positional argument``, because a ``str`` subclass is reconstructed by
        calling ``__new__`` with the string alone.  Nothing copies a
        ``LibraryQuery`` today; this is a trap disarmed rather than a bug fixed.

        **And it is not the only guard.**  ``library._band_bounds`` parses the
        key back out of the string, because a plain ``str`` equal to one of
        these compares AND hashes equal to it — and §21.13 nominates a cache
        keyed by ``LibraryQuery`` equality as the first optimisation to try.
        """
        return (self.lo, self.hi)


#: §21.5's ``prefers-reduced-motion``, as a flag rather than a query.
#:
#: **Qt cannot answer this and the first version pretended it could.**  It read
#: ``QStyleHints.useHoverEffects()``, which reports hover *styling* and nothing
#: about animation — and which is ``False`` under the offscreen platform, so the
#: sweep never ran at all, in the smoke test included.  "Wrong-but-safe in both
#: directions" was true of the exception branch and false of that one: it was
#: the whole feature silently disappearing.
#:
#: What §21.5 actually requires is met by the **structure** and not by a query:
#: the motion is a transition between two states rather than a performance laid
#: over one, so setting this to True gives the same event arrived at instantly.
#: When Qt grows a real hint, or the app grows a setting, this is its one
#: caller.
REDUCED_MOTION = False


def _reduced_motion() -> bool:
    return REDUCED_MOTION
