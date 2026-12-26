"""The tile, the rail, and the highlight band.

These belong together and belong to neither page.  ``LAYOUT.md`` §9.7 is
explicit about why: a tile click opens the highlight identically on Home and
on Explore, so the behaviour lives in ``TileRow`` and **no page is allowed to
special-case what a tile click does.**  The moment one does, the shared row
stops being shared.  Recently Watched, Watchlist and every genre rail are the
same class with different content.

Nothing here reads data.  A row is handed a sequence of **items** — anything
carrying ``title_text``, ``meta_text`` and ``wash_index`` — and draws them.
``app/library.py`` produces those as ``RailItem``, and this module deliberately
does not import it: a rail filled from the library, from the profile, from a
search or from a test fixture is the same row, and the moment `TileRow` knows
the name of the class that fills it there is a data layer inside it.

**The wash comes off the item, not off the tile's place in the row.**  It used
to be ``index_base + i``, which meant a film painted one picture in the
Watchlist rail and a different one in the Drama rail — the precise opposite of
what §6 and ``MediaRef``'s own docstring say the wash is for.  ``index_base``
went with it; the surviving ``index`` is a tile's position in its own row, used
for nothing but tracking which tile opened the band.

The highlight's direction is worth recording, because it is not what an
earlier draft of §9.7 specified.  That draft inserted the band above the row
and compensated the scroll so **the row stayed put under the cursor**.  What
is built here instead pushes the row *down*: the band appears above it, the
row and everything below it move down by the band's height, and clicking the
same tile again collapses it and moves them back up.  Chosen deliberately.  It
gives up the row-stays-put property and gains the absence of the scroll-offset
correction that property requires — the panel simply occupies layout space
like anything else, and there is no frame in which geometry and scroll
position have to be changed together.
"""

from dataclasses import dataclass, replace

from PySide6.QtCore import Qt, QPointF, QRect, QRectF, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QPainter, QPainterPath, QPen,
                           QPolygonF)
from PySide6.QtWidgets import QWidget

# ``stills`` is a BACKEND — Qt and ``theme`` and nothing else — so importing it
# here does not breach the docstring's rule above.  That rule is about DATA
# layers: this module must not learn the name of the class that fills a rail.
# Cutting a frame out of a file is not data, it is drawing, and ``home_page``
# already imports this same module to paint the Top 4's triangles.
from . import stills, theme, user_tags
from .wash import paint_wash
from .widgets import (FacetButton, FlyoutMenu, HexButton, IconDiamondButton,
                      TextAction, diamond, draw_glyph, draw_text, hexagon,
                      panel, text_width, triangle)

#: What a rail head's right-hand text action says — §9.13's "the head opens
#: all of them", and §9.12's two home rails.
#:
#: **The one place the phrase lives.**  ``from_rail`` puts it on every Explore
#: rail and ``HomePage`` imports it for Recently Watched and Watchlist, so a
#: user who has opened one rail in full has learned the gesture for all of
#: them — two spellings of one action would teach it twice, and two literals
#: would let the spellings drift apart without anything noticing.  It lives
#: here, next to ``from_rail``, rather than in ``theme.py``, because it is not
#: a token — nothing measures against it.
#:
#: **Renamed from ``CAPPED_RAIL_ACTION``, 2026-09-20.**  Until then only a
#: capped rail carried the action, so the old name described its one user; now
#: every rail can be unrolled and the name would have been a lie about what
#: the action means.  The words on screen did not change.
SEE_ALL_ACTION = "See all →"


class MediaTile(QWidget):
    """One 150 × 118 title: wash thumbnail, title, meta.

    A plain ``QWidget`` and not a ``FacetButton``: a tile has no Facet shape,
    no border and no hover surface — it is the app's one legal rectangle — so
    it shares none of the button base's paint helpers, only its click.

    Two marks, and they are **not a pair** — an earlier version of this
    docstring said they were and it was wrong in a way that mattered.
    ``progress`` is a property of the RAIL: only Recently Watched passes one,
    and it draws the watched strip along the thumbnail's foot.  The chip is a
    property of the TITLE: it is the watchlist bookmark, it is set from the
    profile through ``set_in_watchlist``, and it appears on any tile anywhere
    whose title is on the list — including an Explore genre rail, which is the
    whole point (§9.12).  A tile can therefore carry both, and the geometry
    already allowed it without anything moving: the strip is
    ``TILE_PROGRESS_W`` 3 at the bottom and the chip is ``TILE_CHIP_INSET`` 6
    from the top-right corner.

    ``remove`` is the See All popup's mode and nothing else sets it (§9.12).
    It swaps what is drawn INSIDE the chip — the accent pennant becomes a bin
    in ``DESTRUCTIVE_BASE`` — and arms the hover marking in the same hue, which
    is what says that pressing this tile now removes it rather than opening it.
    The container does not change: same circle, same fill, same border.
    """

    clicked = Signal(int)

    def __init__(self, index: int, item, parent=None,
                 progress: float = None, in_watchlist: bool = False):
        super().__init__(parent)
        self.index = index
        #: The row this tile draws.  Kept whole rather than unpacked into three
        #: attributes so that ``media_id`` is reachable — the highlight band,
        #: playback and the watchlist chip all need to know *which title* was
        #: clicked, and a tile that had only kept its two strings could not say.
        self.item = item
        #: A ``stills.StillView`` when this title has a picture, else ``None``.
        #: The tile is handed one by its ROW and never asks for it: a hundred
        #: tiles each reaching for a data layer is the paint path
        #: ``set_watchlist`` already refused, and a tile must not learn that
        #: ffmpeg exists.
        self._picture = None
        self._progress = progress
        self._in_watchlist = bool(in_watchlist)
        self._remove = False
        self._selected = False
        self._hover = False
        self.setFixedSize(theme.TILE_W, theme.RAIL_TRACK_H)
        self.setCursor(Qt.PointingHandCursor)

    def set_in_watchlist(self, on: bool):
        """Named for ``UserProfile.in_watchlist``, which is what answers it.

        The same question asked and answered; §16's rule is that the two must
        not read as different ones.  This is the ONLY thing that decides
        whether the chip is drawn — a rail cannot turn it on for a tile whose
        title is not on the list, which is exactly what ``chip=True`` used to
        do on the home watchlist rail.
        """
        on = bool(on)
        if self._in_watchlist != on:
            self._in_watchlist = on
            self.update()

    def in_watchlist(self) -> bool:
        return self._in_watchlist

    def set_picture(self, view) -> None:
        """This title's picture, or ``None`` for the wash — §24.

        Repaints **this widget only**.  The alternative a page reaches for is
        rebuilding its rails, and that is wrong twice over: ``RailPool``
        re-deals its themes and directors, so a rebuild fired because one frame
        landed would reshuffle the row under the cursor; and it would re-run
        every rail's SQL to change 150 x 84 pixels.
        """
        if self._picture is None and view is None:
            return
        if (self._picture is not None and view is not None
                and self._picture.path == view.path
                and self._picture.focus_x == view.focus_x
                and self._picture.focus_y == view.focus_y
                and self._picture.zoom == view.zoom):
            return
        self._picture = view
        self.update()

    def picture(self):
        return self._picture

    def progress(self):
        """The strip's fraction, or ``None``.  Read by ``TileRow`` when it
        hands its own contents to the See All popup, so the popup shows the
        marks the rail shows without recomputing them."""
        return self._progress

    def set_remove_mode(self, on: bool):
        on = bool(on)
        if self._remove != on:
            self._remove = on
            self.update()

    def remove_mode(self) -> bool:
        return self._remove

    def set_selected(self, on: bool):
        if self._selected != on:
            self._selected = on
            self.update()

    def is_selected(self) -> bool:
        return self._selected

    def enterEvent(self, event):
        self.set_hover(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.set_hover(False)
        super().leaveEvent(event)

    def set_hover(self, on: bool):
        """Say what is under the pointer when the TILE moved and it did not.

        Qt fires ``enterEvent`` when the cursor crosses into a widget and not
        when a widget slides underneath a cursor that has not moved — so a
        container that scrolls has to recompute this itself, or the marking
        stays on the tile that *was* there.  ``FlyoutMenu.wheelEvent`` already
        makes the same correction for its rows and says so; ``TileGrid`` is the
        second place that needs it, and in remove mode a stale marking is a
        tile armed for deletion that is not the one being pointed at.
        """
        on = bool(on)
        if self._hover != on:
            self._hover = on
            self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.index)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        thumb = QRectF(0, 0, theme.TILE_W, theme.TILE_THUMB_H)
        # **The wash is painted first and the picture over it, always** — it is
        # not a placeholder that gets swapped out.  A title with no local file
        # keeps its wash for ever (most of a 2.84 M catalogue), a drive that is
        # unplugged shows it again, and a frame that will not decode falls back
        # to it with nothing on screen announcing a failure.  §6 stays the
        # app's identity system; §24 covers it up where it can.
        if not (self._picture is not None
                and stills.paint_still(p, thumb, QPolygonF(thumb),
                                       self._picture)):
            paint_wash(p, thumb, self.item.wash_index)

        if self._progress is not None:
            self._paint_progress(p, thumb)
        if self._in_watchlist:
            self._paint_chip(p, thumb)

        # The only marking a tile carries.  §9.7 never says how an open tile
        # is shown, and something has to be — with the band blank there is
        # otherwise no way to tell which tile opened it.  A hairline on the
        # thumbnail rather than a fill, so the wash still reads.
        #
        # In remove mode it is also the mode-error answer, and it is answered
        # where mode errors are: on the thing under the cursor.  The hairline
        # takes the destructive hue and thickens to BORDER_W, so the tile you
        # are about to press says what pressing it does BEFORE you press it.
        mark = theme.DESTRUCTIVE_BASE if self._remove else theme.ACCENT_BASE
        if self._selected or self._hover:
            width = (theme.BORDER_W if (self._selected or self._remove)
                     else theme.RULE_W)
            p.setPen(QPen(QColor(mark), width))
            p.setBrush(Qt.NoBrush)
            p.drawRect(thumb.adjusted(0.75, 0.75, -0.75, -0.75))

        y = theme.TILE_THUMB_H + theme.SP_S
        draw_text(p, QRectF(0, y, theme.TILE_W, theme.T_TILE_TITLE.px + 2),
                  self.item.title_text, theme.T_TILE_TITLE,
                  mark if (self._selected or (self._remove and self._hover))
                  else theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)

        y += theme.T_TILE_TITLE.px + theme.SP_HAIR
        draw_text(p, QRectF(0, y, theme.TILE_W, theme.T_TILE_META.px + 2),
                  self.item.meta_text, theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        p.end()

    # -------------------------------------------------------------- the marks
    def _paint_progress(self, p: QPainter, thumb: QRectF):
        """The watched strip: ``TILE_PROGRESS_W`` along the thumbnail's foot.

        Track first, then the fill.  The design says only "filled in ACCENT",
        but a fill with no track states how far in without stating how far
        there is to go, and the resume hairline it echoes has both.
        """
        y = thumb.bottom() - theme.TILE_PROGRESS_W
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(*theme.LINE_TRACK_RGBA))
        p.drawRect(QRectF(0, y, thumb.width(), theme.TILE_PROGRESS_W))
        p.setBrush(QColor(theme.ACCENT_BASE))
        p.drawRect(QRectF(0, y, thumb.width() * max(0.0, min(1.0, self._progress)),
                          theme.TILE_PROGRESS_W))

    def _paint_chip(self, p: QPainter, thumb: QRectF):
        """The watchlist mark, ``TILE_CHIP_INSET`` from the top-right corner.

        This is the app's one circular container, and it is the design's word
        rather than a slip: at ``TILE_CHIP`` 22 a diamond leaves about 11 px
        of usable interior, which will not hold a legible bookmark, and the
        diamond big enough to hold one covers a quarter of the thumbnail.  The chip
        also sits *on* a picture rather than on the page, where the family's job
        — making the controls read as one system — is not being done anyway.

        **The container never changes, and only what is inside it does.**  Same
        circle, same ``SURFACE_CONTROL`` fill, same ``LINE_CONTROL`` 1.5 border
        in both modes.  That is what makes §9.12's remove mode cost no geometry,
        no second hit target and no arithmetic: the mark swaps and nothing else.
        """
        d = theme.TILE_CHIP
        box = QRectF(thumb.right() - theme.TILE_CHIP_INSET - d,
                     thumb.top() + theme.TILE_CHIP_INSET, d, d)
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(QColor(theme.SURFACE_CONTROL))
        p.drawEllipse(box)

        cx, cy = box.center().x(), box.center().y()
        p.setPen(Qt.NoPen)
        if self._remove:
            self._paint_bin(p, cx, cy)
            return

        # A pennant: the bookmark's notched foot, drawn as a polygon so it stays
        # straight-edged like everything else painted in this app.
        w, h = d * 0.34, d * 0.44
        x0, x1 = cx - w / 2, cx + w / 2
        y0, y1 = cy - h / 2, cy + h / 2
        p.setBrush(QColor(theme.ACCENT_BASE))
        p.drawPolygon(QPolygonF([
            QPointF(x0, y0), QPointF(x1, y0), QPointF(x1, y1),
            QPointF(cx, y1 - h * 0.32), QPointF(x0, y1),
        ]))

    #: The bin's sheet size inside a 22 px chip.  Painted, not addressable.
    BIN_GLYPH = 14.0

    def _paint_bin(self, p: QPainter, cx: float, cy: float):
        """The remove mark: a lid bar over a tapered body, and nothing else.

        **It is deliberately not in ``_GLYPHS``.**  That table holds the six
        marks a control takes BY NAME; the settings gear, the Home button's
        sheets and the log popup's pencil are each painted inside the one
        control that owns them, because §6 records that an addressable glyph
        with a single caller reads as load-bearing to the next person.  This
        has one caller — this method — and belongs beside the pennant it
        replaces.

        Drawn on the same 24-unit sheet ``_nod`` and ``_pencil`` use, as two
        filled straight-edged polygons.  §4's family has no bin, and
        ``_pencil`` is the precedent for a mark with no member to borrow:
        mitred, never rounded, so it stays in the same hand as ``play`` and
        ``rewind``.  The ribs a bin usually carries are left out because at
        this size they are noise — ``EntryEnjoymentSegment``'s own reason for
        being three strokes and no picture.
        """
        k = self.BIN_GLYPH / 24.0

        def q(x, y):
            # The mark's own bounding box is centred on the chip, so its
            # visual centre is the circle's and not the sheet's.
            return QPointF(cx + (x - 12.0) * k, cy + (y - 13.0) * k)

        p.setBrush(QColor(theme.DESTRUCTIVE_BASE))
        p.drawPolygon(QPolygonF([q(4.6, 5.6), q(19.4, 5.6),
                                 q(19.4, 7.6), q(4.6, 7.6)]))
        p.drawPolygon(QPolygonF([q(6.9, 9.0), q(17.1, 9.0),
                                 q(15.6, 20.4), q(8.4, 20.4)]))


#: How long one frame is held before the strip advances, and how often the
#: bar's fill is repainted while it is.  **Behaviour, so they live here and not
#: in `theme.py`** — §1–§8 are pixels at the artboard and a dwell is not one,
#: which is the rule `player_page.py` states for `PLAYER_IDLE_MS`.  (The
#: strip's ffmpeg settings sit in `theme.py` §8.10; they predate that rule and
#: moving them is a rename, not a side effect of this.)
#:
#: 2.5 s is Ian's, 2026-08-25, over the 4 s proposed: a 56 px segment then
#: moves 22 px/s, which at 50 ms is 1.1 px a tick — smooth at this size, and
#: nothing here needs 60 fps.
STRIP_DWELL_MS = 2500
STRIP_TICK_MS = 50


class StillStrip(QWidget):
    """Zone one: the picture, and the five-segment bar under it.

    **One widget hit-testing five columns**, not five child widgets — the
    arrangement ``SourceToggle`` already uses.  Five children would be five
    focus stops for what is one control, and the bar is three pixels tall.

    The bar is ``MediaTile``'s progress strip divided in five: same
    ``TILE_PROGRESS_W``, same ``LINE_TRACK`` under ``ACCENT_BASE``.  The
    selected segment is filled and the others are track, and that is all it
    says — **nothing moves**.  A click is a cut, exactly like rail paging;
    there is no dwell timer and no cross-fade, so there is also nothing to
    pause, resume or reset when the panel closes.

    With no stills it paints the wash and **hides the bar**, because one still
    is not a strip.  That is the state it opens in, the state it holds for the
    second or two a cut takes, and the state it keeps for ever on a title with
    no probed copy — so the wait needed no design of its own.

    **Frames arrive one at a time and each is drawn as it lands.**
    ``add_still`` appends; the picture appears with the first and the bar fills
    in behind it.  Segments are drawn at their FINAL positions from the start —
    segment 3 appears where segment 3 always lives — so the bar gains marks
    rather than growing and re-laying-out.  Nothing here has to know that; it
    falls out of indexing by slot.

    Each segment draws ``HL_SEG_W`` × ``HL_SEG_H`` and hit-tests
    ``HL_SEG_W`` × ``HIT_MIN``, the box bottom-aligned to the zone so it rises
    into the picture's foot and never leaves the inner 180.  ``BackButton``'s
    rule, and it costs nothing because the picture is not clickable — only
    WATCH plays.

    The picture is ``stills.paint_still`` at the default framing, and that is
    not a shortcut: ``HL_STILL_W`` × ``HL_STILL_H`` is 16∶9 to the pixel and a
    default ``StillView`` is centred cover-fit, so a 16∶9 source fills the zone
    exactly, a scope frame centre-crops and a 4∶3 one pillarboxes in
    ``STILL_VOID``.  Every one of those is the right answer, for no code.
    """

    still_selected = Signal(int)
    #: The bin was pressed on the frame now showing.  Carries the **slot**
    #: (1-based, the number the file is named after), never the display index:
    #: a strip whose third cut failed compacts, so the two are not the same
    #: number and binning by index would throw away a different moment from
    #: the one on screen.
    still_binned = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(theme.HL_STILL_W, theme.HL_INNER_H)
        self.setMouseTracking(True)
        self._wash_index = 0
        self._stills = ()
        #: Which slot each frame came out of, parallel to ``_stills``.
        self._slots = ()
        self._current = 0
        #: A slot asked for by ``select_slot`` that is not here yet — the one
        #: the bin just emptied.  Until its frame lands the strip shows the
        #: wash in its place and the ride stands still, so binning the fourth
        #: frame never shows the first.  Cleared by ``set_stills`` and by the
        #: frame arriving.
        self._pending_slot = 0
        self._bin_hot = False
        self._bin_live = False
        #: The pointer is somewhere in this zone.  **Kept rather than asking
        #: ``underMouse()``**: that answers from the window system, so it is
        #: false for a widget the test never showed, and a control that cannot
        #: be tested is a control that will one day stop working quietly.
        self._zone_hot = False
        #: Milliseconds the current frame has been up.  The ride's only state.
        self._dwell = 0
        #: The band has a menu open over this title and the ride must not move
        #: — §24.  Separate from ``_zone_hot`` because they end differently: a
        #: cursor leaves on its own, a menu is closed.
        self._held = False
        self._ride = QTimer(self)
        self._ride.setInterval(STRIP_TICK_MS)
        self._ride.timeout.connect(self._tick)

    def set_wash_index(self, index: int):
        self._wash_index = int(index or 0)
        self.update()

    def set_stills(self, paths):
        """Replace the frames outright — what a band being refilled calls, with
        ``()``, before anything has been cut for the new title."""
        self._stills = tuple(paths or ())
        self._slots = tuple(range(1, len(self._stills) + 1))
        self._current = 0
        self._pending_slot = 0
        self._dwell = 0
        self._apply_ride()
        self._apply_cursor()
        self.update()

    def select_slot(self, slot: int) -> bool:
        """Show the frame that came out of ``slot``, if it is here.

        What a bin uses to put the selection back where it was: the band clears
        and refills the strip to replace one frame, and landing back on slot 1
        would make binning the fourth frame look like it had done something to
        the first.

        **A slot that is not here yet is remembered, not refused.**  The refill
        cuts in slot order and the binned slot is the one with no cache hit, so
        at the moment the bin asks, that slot and every slot after it are
        still on their way — returning False and leaving ``_current`` at 0 was
        exactly the reset to the first frame this method exists to prevent.
        The selection parks on the empty slot (wash, bar at its segment, ride
        held) and ``add_still`` completes it when the frame lands.
        """
        slot = int(slot or 0)
        if slot in self._slots:
            self._current = self._slots.index(slot)
            self._pending_slot = 0
            self._dwell = 0
            self._apply_ride()
            self.update()
            return True
        self._pending_slot = slot
        self._dwell = 0
        self._apply_ride()
        self.update()
        return False

    def pending_slot(self) -> int:
        return self._pending_slot

    def set_bin_live(self, live: bool):
        """Whether the bin may be drawn at all — the band's call.

        It is **off while the cutter is running**: `StripCutter` drives one
        `StillCutter` in sequence, so a re-cut fired mid-run would have to
        cancel the rest or queue behind it. Not painting the control is the
        honest version of a refusal (§9.7).
        """
        live = bool(live)
        if self._bin_live != live:
            self._bin_live = live
            self.update()

    def add_still(self, path: str, slot: int = 0):
        """One more frame has landed.  Appended in slot order.

        The **first** is what makes the picture appear, and the selection stays
        on it as the rest arrive: a strip that re-pointed itself at each new
        frame would flick through four pictures in as many seconds, which is
        the animation §9.7 struck.
        """
        if not path:
            return
        self._stills = self._stills + (str(path),)
        self._slots = self._slots + (int(slot) or len(self._stills),)
        if self._pending_slot and self._slots[-1] == self._pending_slot:
            self._current = len(self._slots) - 1
            self._pending_slot = 0
            self._dwell = 0
        self._apply_ride()
        self._apply_cursor()
        self.update()

    def _apply_cursor(self):
        # The hand appears only once there is a bar to click.  A pointing
        # cursor over a lone frame promises a control that is not there yet.
        self.setCursor(Qt.PointingHandCursor if self.has_stills()
                       else Qt.ArrowCursor)

    def stills(self) -> tuple:
        return self._stills

    def has_stills(self) -> bool:
        return len(self._stills) > 1

    def current(self) -> int:
        return self._current

    # -------------------------------------------------------------- the ride
    def _apply_ride(self):
        """Run the clock exactly while there is a bar to move.

        ``has_stills()`` is ``len > 1`` — one still is not a strip — so a title
        with a single cut frame holds it and nothing ticks.
        """
        # Three ways to stand still, and only one of them is about the data.
        # A cursor on the picture holds it because you are looking at it; a
        # menu holds it because you are about to act on it (§24).
        if (self.has_stills() and not self._zone_hot and not self._held
                and not self._pending_slot):
            if not self._ride.isActive():
                self._ride.start()
        else:
            self._ride.stop()

    def stop_ride(self):
        """The band closed.  **A hidden widget's ``QTimer`` keeps firing**, so
        this is not the same thing as being invisible — it is the same class of
        bug as a strip run outliving the band it was cut for."""
        self._ride.stop()

    def is_riding(self) -> bool:
        return self._ride.isActive()

    def dwell_fraction(self) -> float:
        """How far through the current frame the ride is, 0–1."""
        return min(1.0, self._dwell / float(STRIP_DWELL_MS))

    def _tick(self):
        """One 50 ms step — and **only the bar is repainted**.

        ``update()`` with no argument would repaint a 304 × 171 decoded frame
        twenty times a second for a 3 px bar. The rect is the whole performance
        story of this feature; do not "simplify" it away.
        """
        if not self.has_stills():
            self._ride.stop()
            return
        self._dwell += STRIP_TICK_MS
        if self._dwell < STRIP_DWELL_MS:
            y = theme.HL_STILL_H + theme.SP_XS
            self.update(QRect(0, y, theme.HL_STILL_W, theme.HL_SEG_H))
            return
        # The picture changes, so this one is a full repaint — and it is a CUT,
        # not a fade: §9.7's "one swap, no fade" survives the strip learning to
        # move, because the only thing that moves is the bar.
        self._dwell = 0
        self._current = (self._current + 1) % len(self._stills)
        self.update()

    # --------------------------------------------------------------- the bin
    def bin_rect(self) -> QRectF:
        """The bin's hit box: `HIT_MIN` square in the picture's top-left.

        It cannot collide with the bar, whose own band is the bottom `HIT_MIN`
        of a 180 px zone — 136 down. Painted smaller than it is hit, which is
        `BackButton`'s rule and `MOD_BOX`'s.
        """
        return QRectF(0.0, 0.0, float(theme.HIT_MIN), float(theme.HIT_MIN))

    def bin_showing(self) -> bool:
        """Drawn only while the cursor is in the zone, there is a frame to
        throw away, and the band says the cutter is idle."""
        return bool(self._bin_live and self._stills and self._zone_hot)

    def current_slot(self) -> int:
        if self._pending_slot:
            return 0        # nothing on screen to throw away
        if 0 <= self._current < len(self._slots):
            return self._slots[self._current]
        return 0

    def _bar_index(self) -> int:
        """Which segment the bar marks as current.

        ``_current`` while a frame is showing; the pending slot's own segment
        while its replacement cuts.  Frames land in slot order, so a pending
        slot's segment is ``slot - 1`` and everything before it is already
        here.
        """
        if self._pending_slot:
            return self._pending_slot - 1
        return self._current

    def enterEvent(self, event):
        self._zone_hot = True
        self._apply_ride()
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._zone_hot = False
        self._bin_hot = False
        self._apply_ride()
        self.update()
        super().leaveEvent(event)

    def set_held(self, on: bool) -> None:
        """Freeze the ride because a menu is open over this band — §24.

        **Hovering is not enough on its own.**  The hexes are in the identity
        zone, so the cursor leaves the picture on the way to them and the ride
        would start again mid-journey; you would open the menu on one frame and
        *Use as tile picture* would act on another.  That is the entire reason
        this exists, and deleting it produces a bug with no symptom — the wrong
        frame is still a real frame from the same film.
        """
        on = bool(on)
        if self._held == on:
            return
        self._held = on
        self._apply_ride()

    def is_held(self) -> bool:
        return self._held

    def mouseMoveEvent(self, event):
        hot = (self.bin_showing()
               and self.bin_rect().contains(event.position()))
        if hot != self._bin_hot:
            self._bin_hot = hot
            self.update(self.bin_rect().toAlignedRect())
        super().mouseMoveEvent(event)

    def _segment_at(self, x: float):
        if not self.has_stills():
            return None
        step = theme.HL_SEG_W + theme.HL_SEG_GAP
        for i in range(min(len(self._stills), theme.HL_SEG_COUNT)):
            if i * step <= x < i * step + theme.HL_SEG_W:
                return i
        return None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.bin_showing() \
                and self.bin_rect().contains(event.position()):
            if self.current_slot():
                self.still_binned.emit(self.current_slot())
            event.accept()
            return
        if event.button() == Qt.LeftButton and event.position().y() >= (
                theme.HL_INNER_H - theme.HIT_MIN):
            index = self._segment_at(event.position().x())
            if index is not None:
                # **A click selects and restarts that frame's dwell; it does
                # not stop the ride.**  There is no paused look to paint, and a
                # mode with nothing on screen to show it is worse than no mode.
                self._current = index
                self._pending_slot = 0
                self._dwell = 0
                self._apply_ride()
                self.still_selected.emit(index)
                self.update()
                event.accept()
                return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        picture = QRectF(0, 0, theme.HL_STILL_W, theme.HL_STILL_H)

        # The cut frame if there is one, and the wash if there is not.  The
        # wash is not a placeholder here — it is what a tile shows for this
        # same title, from this same index (§6), so the band opening on a
        # title with no frames yet still shows the picture the tile showed.
        drawn = False
        # A pending slot is an empty one: the frame it held is gone and its
        # replacement is cutting, so the wash — not the first frame — is what
        # stands in for it.
        current = self._bar_index()
        if not self._pending_slot and 0 <= current < len(self._stills):
            drawn = stills.paint_still(p, picture, QPolygonF(picture),
                                       stills.StillView(
                                           self._stills[current]))
        if not drawn:
            paint_wash(p, picture, self._wash_index)

        if self.has_stills() or self._pending_slot:
            # **The fill accumulates and then resets — a story bar.**  Segments
            # already shown stay filled, the current one fills left to right
            # over its dwell, and the ones to come are track.  That is what
            # "the darker bar spreading across the 5 little cars" describes;
            # a lone runner with everything else empty would read as a position
            # rather than as a spread.  ACCENT_BASE, which is the app's one
            # progress colour (the tile's strip, the player's scrub) — Ian's
            # call, 2026-08-25.
            y = theme.HL_STILL_H + theme.SP_XS
            p.setPen(Qt.NoPen)
            # A pending slot keeps its segment on the bar as bare track — the
            # frames after it have not landed either, and a bar that shrank
            # to three marks would say the strip had lost two, not one.
            shown = max(len(self._stills), self._pending_slot)
            for i in range(min(shown, theme.HL_SEG_COUNT)):
                x = i * (theme.HL_SEG_W + theme.HL_SEG_GAP)
                p.setBrush(QColor(*theme.LINE_TRACK_RGBA))
                p.drawRect(QRectF(x, y, theme.HL_SEG_W, theme.HL_SEG_H))
                if i > current:
                    continue
                run = (theme.HL_SEG_W if i < current
                       else theme.HL_SEG_W * self.dwell_fraction())
                if run > 0:
                    p.setBrush(QColor(theme.ACCENT_BASE))
                    p.drawRect(QRectF(x, y, run, theme.HL_SEG_H))

        if self.bin_showing():
            self._paint_bin(p)
        p.end()

    #: The bin's sheet size inside its HIT_MIN box.  Painted, not addressable.
    BIN_GLYPH = 18.0

    def _paint_bin(self, p: QPainter):
        """A dark scrim and the bin mark, top-left of the picture.

        **The scrim is not decoration.**  A bare glyph on a photograph vanishes
        into a light frame, and this one sits on whatever the film happened to
        be doing; the tile's own bin solves the same problem with a filled
        circle, which is where the treatment comes from.  It is drawn as a
        chamfered `panel()` rather than a circle because a circle here would be
        the app's second one and the first is `TILE_CHIP`'s, which had a reason
        (§4).

        The mark is `DESTRUCTIVE_BASE` under the cursor and a light ink at
        rest, which is `CreditRow`'s hover grammar: the affordance appears when
        the pointer is on it and the control is legible before that.
        """
        box = self.bin_rect().adjusted(theme.SP_XS, theme.SP_XS,
                                       -theme.SP_XS, -theme.SP_XS)
        deep = QColor(theme.SURFACE_DEEP)
        deep.setAlphaF(0.72 if self._bin_hot else 0.55)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(deep))
        p.drawPolygon(panel(box, theme.MOD_CHAMFER / 2.0))

        k = self.BIN_GLYPH / 24.0
        cx, cy = box.center().x(), box.center().y()

        def q(x, y):
            return QPointF(cx + (x - 12.0) * k, cy + (y - 13.0) * k)

        p.setBrush(QColor(theme.DESTRUCTIVE_BASE if self._bin_hot
                          else theme.TEXT_PRIMARY))
        p.drawPolygon(QPolygonF([q(4.6, 5.6), q(19.4, 5.6),
                                 q(19.4, 7.6), q(4.6, 7.6)]))
        p.drawPolygon(QPolygonF([q(6.9, 9.0), q(17.1, 9.0),
                                 q(15.6, 20.4), q(8.4, 20.4)]))


class FormatBubble(FacetButton):
    """One owned form — ``4K HDR10``, ``1080p ×58`` — and the copy WATCH opens.

    A ``HexButton`` in everything but the notch, which is why it is its own
    class rather than an argument: ``HexButton`` paints at ``HEX_NOTCH`` 20, a
    168 px pill's number that would swallow a 22 px shape whole.

    **Selection is the flyouts' `active` state, never `accent`.**  Two solid
    accent objects in one panel and neither reads as primary — accent stays
    WATCH's alone, so a selected bubble is an accent *edge* over
    ``SURFACE_CONTROL_HOVER``.

    The widget is ``HIT_MIN`` 44 tall with the ``HL_BUBBLE_H`` 22 hexagon
    centred in it, and only the hexagon answers the mouse (Ian, 2026-12-25).
    §8.10 asserts that the 44 clears the meta line above and the action row
    below.
    """

    def __init__(self, label: str, parent=None, pad: int = None):
        super().__init__(parent)
        self._label = label
        self._selected = False
        pad = theme.HL_BUBBLE_PAD if pad is None else pad
        width = round(text_width(label, theme.T_MICRO)
                      + 2 * (pad + theme.HL_BUBBLE_NOTCH))
        self.setFixedSize(width, theme.HIT_MIN)
        self.setAccessibleName(label)

    def label(self) -> str:
        return self._label

    def set_selected(self, on: bool):
        if self._selected != on:
            self._selected = on
            self.update()

    def is_selected(self) -> bool:
        return self._selected

    def _box(self) -> QRectF:
        top = (theme.HIT_MIN - theme.HL_BUBBLE_H) / 2.0
        return QRectF(0, top, self.width(), theme.HL_BUBBLE_H)

    def click_shapes(self):
        return (hexagon(self._box(), theme.HL_BUBBLE_NOTCH),)

    def paint_body(self, p: QPainter):
        box = self._box()
        lit = self.hot or self._selected
        p.setPen(QPen(QColor(theme.ACCENT_BASE) if lit
                      else QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL_HOVER if lit
                                 else theme.SURFACE_CONTROL)))
        p.drawPolygon(hexagon(box, theme.HL_BUBBLE_NOTCH, self.body_inset()))
        draw_text(p, box, self._label, theme.T_MICRO,
                  theme.TEXT_PRIMARY if lit else theme.TEXT_SECONDARY,
                  Qt.AlignHCenter | Qt.AlignVCenter)


class CreditRow(FacetButton):
    """One row of zone three: a value and its label, side by side.

    Language, director and cast are **the same shape** — the per-row label is
    what removes the need for DIRECTED BY and CAST headings, and those two
    headings cost 40 px this column does not have.

    **A row, not a `TextAction`.**  Four permanent accent underlines in the
    quietest column would out-shout WATCH, so the affordance is the one the
    app already uses for lists — the ``SURFACE_CONTROL_HOVER`` ground of a
    settings row or a flyout row — with the underline appearing on hover and
    focus only.  Recorded because it is a departure from every other clickable
    label in the app.

    ``person_key`` is the ``nconst`` a click carries.  A row without one is
    the language row: it paints identically at rest and never lights, because
    it is a fact rather than a control.
    """

    activated = Signal(str)

    def __init__(self, value: str, label: str, person_key: str = "",
                 parent=None):
        super().__init__(parent)
        self._value = value
        self._label = label
        self._key = person_key or ""
        self.setFixedSize(theme.HL_CREDIT_W, theme.HL_ROW_H)
        self.setAccessibleName(value)
        if not self._key:
            self.setCursor(Qt.ArrowCursor)
            self.setFocusPolicy(Qt.NoFocus)
        else:
            self.clicked.connect(lambda: self.activated.emit(self._key))

    def is_interactive(self) -> bool:
        return bool(self._key)

    def mousePressEvent(self, event):
        if not self._key:
            event.ignore()
            return
        super().mousePressEvent(event)

    def paint_body(self, p: QPainter):
        """The name, and its role beside it — **one line, since 2026-08-25.**

        The role used to sit UNDER the name.  Five rows in 180 px is 36 each
        (§8.10), the stacked form's ink is 33 of them, and 1.5 px of air with a
        hover ground that fills the whole rect made five rows read as one solid
        column.  Side by side the row is a single 18 px line with 9 px either
        side.

        **The role takes the right and the name takes what is left**, so a long
        name elides against the role rather than under it, and the column reads
        down its left edge the way a table does.  ``AS DOM COBB`` is the
        widest thing the role ever is, and at ``T_MICRO`` that is well under a
        third of 288 — the width the stacked version never used.
        """
        lit = self.hot and bool(self._key)
        if lit:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL_HOVER)))
            p.drawRect(QRectF(self.rect()))

        value_h = round(theme.T_BODY.px * theme.T_BODY.leading)
        y = theme.HL_ROW_PAD
        # **The ink stops a gutter short of the open zone, and the ROW does
        # not.**  ``HL_PICK_X`` is 1164, which is exactly this column's right
        # edge — the band spends its two gutters between zones 1·2 and 2·3 and
        # has none left for 3·4 (`theme.py` §8.10 asserts the sum).  That never
        # showed while the role sat UNDER the name at the left; right-aligned,
        # `DIRECTOR` printed straight into `LOGGED`.  The hover ground still
        # fills the whole 288, because it always did.
        ink_w = theme.HL_CREDIT_W - theme.HL_GUTTER
        label_w = min(text_width(self._label, theme.T_MICRO) + theme.SP_M,
                      ink_w / 2.0)
        name_w = ink_w - label_w
        draw_text(p, QRectF(0, y, name_w, value_h), self._value,
                  theme.T_BODY,
                  theme.TEXT_PRIMARY if lit else theme.TEXT_SECONDARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        if lit:
            w = min(text_width(self._value, theme.T_BODY), name_w)
            rule = y + value_h - 1
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.UNDERLINE_W))
            p.drawLine(QPointF(0, rule), QPointF(w, rule))

        draw_text(p, QRectF(name_w, y, label_w, value_h),
                  self._label, theme.T_MICRO, theme.TEXT_TERTIARY,
                  Qt.AlignRight | Qt.AlignVCenter, elide=True)


class WatchlistDiamond(FacetButton):
    """The band's ``+`` — and it is a **toggle**, which is why it is not
    ``AddDiamondButton``.

    Home's diamond adds a title to the watchlist and says nothing about what is
    already there.  This one answers "is it saved" *and* "save it" with one
    control: filled accent when the title is on the watchlist, the ordinary
    control surface when it is not.  Two behaviours, two names (§16.9) — and
    ``tiles.py`` cannot import ``home_page.py`` anyway, which is the practical
    half of the same answer.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._on = False
        self.setFixedSize(theme.SHAPE_ACTION, theme.SHAPE_ACTION)
        self.setAccessibleName("Watchlist")

    def set_on(self, on: bool):
        if self._on != on:
            self._on = on
            self.setAccessibleName("In watchlist" if on else "Add to watchlist")
            self.update()

    def is_on(self) -> bool:
        return self._on

    def click_shapes(self):
        return (diamond(QRectF(self.rect())),)

    def paint_body(self, p: QPainter):
        box = QRectF(self.rect())
        inset = self.body_inset()
        if self._on:
            edge = QColor(theme.TEXT_ON_ACCENT if self.hot
                          else theme.ACCENT_BASE)
            fill = QColor(theme.ACCENT_BASE)
            ink = QColor(theme.TEXT_ON_ACCENT)
        else:
            edge = (QColor(theme.ACCENT_BASE) if self.hot
                    else QColor(*theme.LINE_CONTROL_RGBA))
            fill = QColor(theme.SURFACE_CONTROL_HOVER if self.hot
                          else theme.SURFACE_CONTROL)
            ink = QColor(theme.ACCENT_BASE if self.hot else theme.TEXT_SECONDARY)
        p.setPen(QPen(edge, theme.BORDER_W))
        p.setBrush(QBrush(fill))
        p.drawPolygon(diamond(box, inset))
        draw_glyph(p, "plus", box.center().x(), box.center().y(),
                   theme.HEX_GLYPH, ink)


class LoggedButton(FacetButton):
    """The band's fifth control: one outlined object holding a mark and a word.

    **The outline is `panel()`** — a rectangle with its top-left and
    bottom-right corners cut at 45°, which is §4's own answer to a rectangle
    and the shape the flyouts, the highlight band and the popup are already
    drawn in.  It wraps the mark *and* the label, so the word is inside the
    control rather than beside it: a dead label next to a live square is a
    defect every user finds in the first minute, and one container makes one
    hit target with no arithmetic.  ``LOGGED_CHAMFER`` is 10 and not
    ``MENU_CHAMFER``'s 20, which is a 248 px flyout's number and would eat a
    44 px outline whole.

    **The mark inside it is a hexagon, hollow or filled** — §4's second shape,
    at ``LOGGED_HEX`` 22 × 14 and notched at half its height the way
    ``TOP4_SLOT_HEX`` is, because ``HEX_NOTCH``'s 20 is a 168 px pill's number.
    Hollow means nothing is logged; filled with ``ACCENT_BASE`` means an entry
    exists.  Fill and no fill is the whole state, so the control says it at a
    glance without a second colour or a word that changes.

    **That state is still not its own, and it is now true.**  This docstring
    used to say the mark read ``log_entry_popup.STUB_HAS_ENTRY`` — a module
    constant that was ``False`` for every title on both pages — and that it had
    no setter at all, which made it the only one of the band's three marks
    without one.  §19.2 gave it ``set_on``, and the constant is gone.

    What did **not** change is the rule the stub was standing in for: the mark
    is set from ``log_changed`` coming back and **never from its own press**
    (§10.4).  Pressing it raises the popup, and the popup is what writes; if
    the write is refused, the mark stays where the file says it is.
    """

    def __init__(self, label: str = "Logged", parent=None):
        super().__init__(parent)
        self._label = label
        self._on = False
        self.setFixedSize(
            round(2 * theme.LOGGED_PAD + theme.LOGGED_HEX[0]
                  + theme.LOGGED_GAP + text_width(label, theme.T_BUTTON)),
            theme.LOGGED_H)
        self.setAccessibleName("Log")

    def label(self) -> str:
        return self._label

    def set_on(self, on: bool):
        """An entry exists, or does not — ``ModifyMark.set_on``'s twin.

        The accessible name flips with the fill for that method's reason: the
        whole state is *filled or hollow*, so a screen reader that only ever
        heard "Log" would be told nothing at all.
        """
        if self._on != bool(on):
            self._on = bool(on)
            self.setAccessibleName("Logged" if self._on else "Log")
            self.update()

    def is_on(self) -> bool:
        return self._on

    def hex_rect(self) -> QRectF:
        w, h = theme.LOGGED_HEX
        return QRectF(theme.LOGGED_PAD, (self.height() - h) / 2.0, w, h)

    def click_shapes(self):
        return (panel(QRectF(self.rect()), theme.LOGGED_CHAMFER),)

    def paint_body(self, p: QPainter):
        p.setPen(self.surface_pen())
        p.setBrush(self.surface_brush())
        p.drawPolygon(panel(QRectF(self.rect()), theme.LOGGED_CHAMFER,
                            self.body_inset()))

        mark = hexagon(self.hex_rect(), theme.LOGGED_HEX_NOTCH)
        if self._on:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
        else:
            p.setPen(QPen(self.ink(), theme.BORDER_W))
            p.setBrush(Qt.NoBrush)
        p.drawPolygon(mark)

        x = theme.LOGGED_PAD + theme.LOGGED_HEX[0] + theme.LOGGED_GAP
        draw_text(p, QRectF(x, 0, self.width() - x - theme.LOGGED_PAD,
                            self.height()),
                  self._label, theme.T_BUTTON,
                  theme.ACCENT_BASE if self.hot else theme.TEXT_SECONDARY,
                  Qt.AlignLeft | Qt.AlignVCenter)


class ModifyMark(FacetButton):
    """The band's sixth control: what the household says about this title.

    **A 14 px diamond and nothing else at rest.**  No surface, no label, no
    accent — ``CreditRow``'s rule one step further: draw the mark, size the
    widget to ``HIT_MIN``, and let hover supply the affordance.  Hovering grows
    the ``panel()`` outline ``LoggedButton`` wears permanently, so the two read
    as controls of the same family without the mark shouting at rest.

    **It was a diamond, and on 2026-08-25 it became three hexes.**  The old
    argument was good and it died with what the control does: *a mark that
    opens a menu of MARKS is the vocabulary drawing itself rather than a
    seventh glyph* — ``MARK_SIZE`` is the indicator in every flyout, on Hide's
    marked rows and on Filter's chosen option.  This now opens a menu of
    **actions** (§9.7), the first row of which opens the marks, so the
    marked-diamond vocabulary no longer describes it and wearing it would be
    the wrong promise.

    Three hexes, because the app's whole shape language is hexagonal and it has
    no circles outside the tile chip.  **Painted here and not in ``_GLYPHS``**,
    for the reason ``MediaTile._paint_bin`` gives: that table holds the marks a
    control takes BY NAME, and an addressable glyph with a single caller reads
    as load-bearing to the next person.  If a second caller ever appears, this
    moves — and the bin moves with it.

    The swap cost **no geometry at all**: ``MOD_BOX`` is still ``HIT_MIN`` and
    the mark is still painted inside it, so ``MOD_X``, ``HL_TITLE_W`` and both
    asserts around them are untouched.  That is ``_paint_chip``'s own argument
    — the container never changes, only what is inside it does.

    Filled ``ACCENT_BASE`` when the title carries a claim, hollow when it does
    not: exactly ``LoggedButton``'s hollow/filled state language in the other
    shape.  ``WatchlistDiamond`` is also an accent-filling diamond, and the two
    are kept apart by 3.4× in size, by a ``plus`` glyph it has and this has
    not, and by sitting in different zones — recorded as an accepted cost
    rather than discovered later.

    Like every other control in the band it **writes nothing**: the fill comes
    back from ``tags_changed``, never from its own click.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._on = False
        self._open = False
        self.setFixedSize(theme.MOD_BOX, theme.MOD_BOX)
        self.setAccessibleName("Modify")

    def set_on(self, on: bool):
        if self._on != bool(on):
            self._on = bool(on)
            self.setAccessibleName("Modified" if self._on else "Modify")
            self.update()

    def is_on(self) -> bool:
        return self._on

    def set_open(self, on: bool):
        """Its menu is showing.  The same persistent state a header hexagon
        takes while its flyout is up — the control stays visible and lit, which
        is why the menu opens beside it rather than over it."""
        if self._open != bool(on):
            self._open = bool(on)
            self.update()

    def is_open(self) -> bool:
        return self._open

    def mark_rect(self) -> QRectF:
        """The row of three, centred in the box — the ONE source for painting.

        Kept at the old name because it is still the same thing: whatever the
        control draws, in the middle of a ``HIT_MIN`` widget.
        """
        w, h = theme.MOD_DOTS_W, theme.MOD_HEX_H
        return QRectF((self.width() - w) / 2.0, (self.height() - h) / 2.0, w, h)

    def hex_at(self, i: int) -> QRectF:
        box = self.mark_rect()
        x = box.left() + i * (theme.MOD_HEX_W + theme.MOD_HEX_GAP)
        return QRectF(x, box.top(), theme.MOD_HEX_W, theme.MOD_HEX_H)

    def click_shapes(self):
        # The outline hover draws, not the three marks inside it.
        return (panel(QRectF(self.rect()), theme.MOD_CHAMFER),)

    def paint_body(self, p: QPainter):
        lit = self.hot or self._open
        if lit:
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.BORDER_W))
            p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL_HOVER)))
            p.drawPolygon(panel(QRectF(self.rect()), theme.MOD_CHAMFER,
                                self.body_inset()))
        # **Filled when the title carries a claim, hollow when it does not** —
        # the diamond's state language, kept exactly, because it is one of the
        # very few places the band shows household data and losing it in a
        # change of shape would be losing a fact, not a decoration.
        if self._on:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
        else:
            p.setPen(QPen(QColor(theme.ACCENT_BASE if lit
                                 else theme.TEXT_TERTIARY), 1.2))
            p.setBrush(Qt.NoBrush)
        for i in range(3):
            # A short hexagon needs a short notch: HEX_NOTCH 20 is a 168 px
            # pill's number and would turn an 8 px hex into a lozenge with no
            # flat left at all.
            p.drawPolygon(hexagon(self.hex_at(i), notch=theme.MOD_HEX_W / 3.0))


class SeasonMenu(FlyoutMenu):
    """The season list — **an ordinary short flyout that needed nothing new.**

    It is a plain ``FlyoutMenu``, and this class exists only to carry the width
    and the note: §9.7 asked whether it should also list the seasons you do
    *not* own, drawn disabled, the way the episode grid was once going to.  The
    answer is no, and it is the same answer the grid ended up with — a season
    the library cannot describe cannot be listed truthfully, because
    ``matched_title.season_count`` counts the seasons you HAVE.
    """

    def __init__(self, parent=None):
        super().__init__((), theme.SEASON_MENU_W, parent)


class EpisodeGrid(QWidget):
    """The episode picker — a **grid**, not a list, and packed.

    A 24-episode season as ``MENU_ROW_H`` rows is 1,056 px of rows in a 900 px
    window before the panel's own padding.  Five ``EP_CELL`` 44 x 44 cells to a
    row makes the same season five rows, and a cell is ``HIT_MIN`` square in
    **both** directions without trying.

    **Only owned episodes, packed, with their real numbers.**  Own 1, 3 and 7
    and this draws three cells reading 1 - 3 - 7, not seven cells with four
    greyed out.  Settled 2026-08-24: *"Id rather it go straight from e1 to e3
    if missing e2."*  It also removes a question nothing could answer honestly
    — how long the season really is — because ``matched_title.episode_count``
    counts the episodes you HAVE, and an incomplete disabled list is worse than
    no disabled list.  The gaps stay perfectly legible from the numerals.

    **It scrolls rather than growing.**  The panel is a child of the band, so
    Qt clips it at ``HIGHLIGHT_H`` however tall it thinks it is — four rows fit
    whole and a fifth must move, which ``theme.py`` §8.10 asserts from both
    directions.  The wheel moves the cells inside it, with no scrollbar and no
    new chrome, because cells clipping at the bottom edge is the same cue the
    eighth tile is to a rail.  ``FlyoutMenu`` already made this argument for
    the country and language lists; this is the third surface to take it.

    ``episode_chosen`` carries the **index into the season's packed list**, not
    the episode number.  Two files can share a number — a two-part finale — so
    the number is not a key, and the index is what the caller already has an
    ordered list to look up.
    """

    episode_chosen = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._episodes = ()
        self._current = -1
        self._hover = -1
        self._scroll = 0
        self.setMouseTracking(True)
        self.setFixedWidth(theme.EP_MENU_W)
        self._apply_height()
        self.hide()

    # ------------------------------------------------------------------ data
    def set_episodes(self, episodes, current: int = -1):
        self._episodes = tuple(episodes or ())
        self._current = int(current)
        self._hover = -1
        self._scroll = 0
        self._apply_height()
        self.update()

    def episodes(self) -> tuple:
        return self._episodes

    def current(self) -> int:
        return self._current

    # --------------------------------------------------------------- metrics
    def rows(self) -> int:
        n = len(self._episodes)
        return (n + theme.EP_COLS - 1) // theme.EP_COLS if n else 0

    def natural_height(self) -> int:
        return round(2 * theme.MENU_PAD[1] + self.rows() * theme.EP_CELL)

    def _apply_height(self):
        self.setFixedHeight(max(1, min(self.natural_height(),
                                       theme.PICK_MENU_MAX_H)))
        self.set_scroll(self._scroll)

    def max_scroll(self) -> int:
        return max(0, self.natural_height() - self.height())

    def scrolls(self) -> bool:
        return self.max_scroll() > 0

    def set_scroll(self, value: int):
        self._scroll = max(0, min(int(value), self.max_scroll()))
        self.update()

    def cell_rect(self, i: int) -> QRectF:
        row, col = divmod(i, theme.EP_COLS)
        return QRectF(theme.MENU_PAD[0] + col * theme.EP_CELL,
                      theme.MENU_PAD[1] + row * theme.EP_CELL - self._scroll,
                      theme.EP_CELL, theme.EP_CELL)

    def cell_index_at(self, pos) -> int:
        for i in range(len(self._episodes)):
            if self.cell_rect(i).contains(QPointF(pos)):
                return i
        return -1

    # ---------------------------------------------------------------- events
    def wheelEvent(self, event):
        if self.scrolls():
            self.set_scroll(self._scroll - event.angleDelta().y())
            # The cells moved and the pointer did not, so a stale hover index
            # would mark the wrong episode — ``FlyoutMenu``'s own lesson.
            self._hover = self.cell_index_at(event.position())
            self.update()
        event.accept()

    def mouseMoveEvent(self, event):
        found = self.cell_index_at(event.position())
        if found != self._hover:
            self._hover = found
            self.update()

    def leaveEvent(self, event):
        if self._hover != -1:
            self._hover = -1
            self.update()

    def mousePressEvent(self, event):
        found = self.cell_index_at(event.position())
        if event.button() == Qt.LeftButton and found >= 0:
            self.episode_chosen.emit(found)
            event.accept()
            return
        super().mousePressEvent(event)

    # -------------------------------------------------------------- painting
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        box = QRectF(self.rect())
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(QColor(theme.SURFACE_CONTROL))
        p.drawPolygon(panel(box, theme.MENU_CHAMFER, theme.BORDER_W / 2))

        clip = QPainterPath()
        clip.addPolygon(panel(box, theme.MENU_CHAMFER, theme.BORDER_W))
        clip.closeSubpath()
        p.save()
        p.setClipPath(clip)
        for i, ep in enumerate(self._episodes):
            cell = self.cell_rect(i)
            if cell.bottom() < 0 or cell.top() > self.height():
                continue
            lit = i == self._hover
            ink = theme.TEXT_SECONDARY
            if i == self._current:
                # The flyouts' own mark, BEHIND the numeral rather than beside
                # it: a 44 px cell has no room for a diamond and a number both,
                # and the selected episode is the one thing this panel must
                # state outright.
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
                mark = QRectF(0, 0, theme.EP_CELL - 8, theme.EP_CELL - 8)
                mark.moveCenter(cell.center())
                p.drawPolygon(diamond(mark))
                ink = theme.TEXT_ON_ACCENT
            elif lit:
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL_HOVER)))
                p.drawRect(cell)
                ink = theme.TEXT_PRIMARY
            draw_text(p, cell, str(ep[1]), theme.T_BUTTON, ink,
                      Qt.AlignHCenter | Qt.AlignVCenter)
        p.restore()
        p.end()


class ModifyMenu(FlyoutMenu):
    """Hide's twin — ``LAYOUT.md`` §9.7.

    Hide subtracts titles from the page by a flag; this sets that flag on one
    title.  Same chamfered panel, same ``MENU_ROW_H`` rows, same 14 px diamond,
    and the same reading of a mark: **marked means it is true of this title.**

    It is a child of the *panel* and not of the page, which is what keeps
    §9.7's rule intact — no page has to be told the band exists in order to
    position a menu for it.  The price is the band's own height: four rows fit
    below ``HL_PAD`` and a fifth is clipped, which ``theme.py`` §8.13 asserts
    from both directions.
    """

    def __init__(self, parent=None):
        super().__init__((), theme.MOD_MENU_W, parent)
        self.set_markable(True)


#: The two rows of ``MoreMenu``.  Keys, not labels, for `FlyoutMenu`'s reason:
#: a row is identified by what it does and printed by what it says.
MORE_OVERWRITE_KEY = "overwrite"
MORE_MULTI_PLAY_KEY = "multi_play"
#: §24.  `MOD_MORE_MAX_ROWS` is 4 and `theme.py` asserts a fifth row is clipped
#: by the band's own height, so ONE row is all that is left after this.
#:
#: **Reframe is not here, and the reason is a shape.**  Window 7 aims a still
#: inside a Top 4 *triangle* — it paints one throughout — and a tile is the
#: app's one legal rectangle.  The stored framing is shape-independent
#: (fractions, §3), so the numbers would travel; what would not is the preview,
#: and a window that shows you a triangle while you aim a rectangle is worse
#: than no window.  Reframing a tile picture wants Window 7 to learn a shape,
#: which is its own patch.
MORE_TILE_PICTURE_KEY = "tile_picture"
#: §9.7d, the fourth and last row there is room for, and it is only there on a
#: title with cropped and uncropped episodes: the correction for a file whose
#: name says nothing and whose shape misled the app.
MORE_VERSION_SWAP_KEY = "swap_versions"
#: What ``version_requested`` carries for that row.  Never a version key —
#: those always hold two bars.
VERSION_SWAP_KEY = "+swap"


class MoreMenu(FlyoutMenu):
    """What the three hexes open — a menu of **actions**, not of marks.

    ``Overwrite`` is what the mark used to do: it opens ``ModifyMenu``, the
    household's claims about this title, in the same place.  Ian's word for
    that surface is *overwrite* and the row says so; the classes, the module
    and the ``MOD_*`` tokens are all still called *modify*, and reconciling the
    two is a rename across a file, a control family and a token block — never a
    side effect of another task (§0).  **Recorded here so the next reader knows
    it is a debt and not a slip.**

    **Not the old menu with two rows added.**  ``theme.py`` §8.13 asserts from
    both directions that four rows fit under ``HL_PAD`` and a fifth does not,
    and the claims list is already at four (Adult, two learned, More…).  Six
    was never available.  The cost of the second level is one extra click to
    tag a title, which is a real regression against §20 and is the price of
    the more menu.

    ``Multi play`` **does nothing, deliberately, and Ian chose that** over a
    disabled row and over leaving it out (2026-08-25).  It collides head-on
    with §9.12's rule that *a signal with no receiver is indistinguishable from
    a broken one*, so it is written down in three places — here, in §9.7 and in
    §13 — because a future session finding a row that does nothing will
    otherwise "fix" it by deleting it.  What it will eventually mean is
    **undecided**; the label is pinned in §16 and must not be guessed at from
    the name.
    """

    ROWS = ((MORE_OVERWRITE_KEY, "Overwrite"),
            (MORE_MULTI_PLAY_KEY, "Multi play"),
            (MORE_TILE_PICTURE_KEY, "Use as tile picture"))
    SWAP_ROW = (MORE_VERSION_SWAP_KEY, "Swap crop labels")
    assert len(ROWS) + 1 <= theme.MOD_MORE_MAX_ROWS

    def __init__(self, parent=None):
        super().__init__(self.ROWS, theme.MOD_MORE_W, parent)

    def set_swappable(self, on: bool):
        rows = self.ROWS + ((self.SWAP_ROW,) if on else ())
        if list(rows) != list(self.rows()):
            self.set_rows(rows)


@dataclass(frozen=True)
class PlayForm:
    """What WATCH asks for (2026-09-07): the bubble's form **and** the
    picker's episode.

    ``file_ids`` is the copy's, exactly as ``TitleCopy.file_ids`` was emitted
    before — ``play_entries`` narrows to that encode.  ``episode_file_id`` is
    the file the picker points at, or ``None`` for a film: ``play_title``
    opens THAT entry, resuming only when it is the one the profile's resume
    names.  Before this the picker steered the strip and nothing else, and a
    series' WATCH always went to the profile's episode whatever the pill
    said (the owner's 2026-09-07 ruling: the pills are the subject).
    Duck-typed like ``TitleCopy`` — ``play_title`` reads ``file_ids`` off
    either.
    """

    file_ids: tuple = ()
    episode_file_id: int = None


class HighlightPanel(QWidget):
    """The band a tile click opens above its row — ``LAYOUT.md`` §9.7.

    Four zones inside ``HL_PAD`` 20, in an inner box of 1320 x 180 that
    ``theme.py`` §8.10 asserts the arithmetic of.  The band **does not grow**:
    ``HIGHLIGHT_H`` stays 220, so §8.1's sums are untouched and Home still
    keeps both rails while one is open.

        stills 304 | identity 500 | credits 288 | open 176

    **It emits intents and never writes.**  This is the rule that keeps §9.7's
    architecture intact and it is not negotiable: the panel does not touch
    ``UserProfile`` and does not start playback.  Four signals go up,
    ``TileRow`` re-emits all four, both pages relay all four *identically*, and
    ``MainWindow`` — which already owns the profile and the libVLC instance —
    acts.  §9.7's actual prohibition survives: no page may special-case what a
    tile click does, and relaying four signals identically is not that.  A
    page-side ``if`` on which rail the click came from would be.

    The bubble and the still strip emit nothing outward: both are panel-local
    selection, and turning them into signals would put playback state in two
    places.

    **What is not built here**, and is marked rather than faked: the extracted
    stills (build item 19), the cast rows and the person page they lead to
    (items 20 and 21), and the season/episode picker in the open zone.  The
    credits column therefore shows its language row and nothing else, and the
    open zone is what it is on a film — empty.
    """

    watch_requested = Signal(str, object)          # media_id, selected form
    start_over_requested = Signal(str, object)
    watchlist_toggled = Signal(str)
    person_requested = Signal(str)                 # nconst
    log_entry_requested = Signal(str)              # media_id
    #: The sixth and seventh intents (§9.7).  ``tag_toggled`` carries what the
    #: household is saying — media id, tag, and whether it is true — and
    #: ``tags_requested`` asks for the popup behind More…  Both take the same
    #: path as the other five and cost nothing new, which is the return on
    #: having relayed the first four identically.
    tag_toggled = Signal(str, str, bool)
    tags_requested = Signal(str)
    #: §24, and all three obey §9.7's rule that **the band asks and never
    #: writes**: a tile picture is a fact about the household, so it goes up to
    #: ``MainWindow`` exactly as a claim or a log entry does.  ``_bin_still``
    #: is the one place this panel touches disk, and its docstring says why —
    #: a cache that regenerates itself is not a fact about anybody.
    #: media_id, file_id, seconds, **and the frame already on disk**.  The path
    #: rides along so nothing downstream has to work out which slot that moment
    #: came from: the 608 px JPEG is right there, and a tile picture is one
    #: scale-and-save away from it with no ffmpeg at all.
    picture_chosen = Signal(str, int, float, str)
    picture_discarded = Signal(str, int, float)   # media_id, file_id, seconds
    #: §9.7d.  media_id and a ``TitleCopy.version_key`` the household just
    #: picked, or ``VERSION_SWAP_KEY`` for "these labels are backwards".
    version_requested = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(theme.HIGHLIGHT_H)
        # **Width only — the height never moves.**  ``HIGHLIGHT_H`` stays 220 so
        # §8.1's sums are untouched, but since 2026-08-27 the band is as wide as
        # the rail it opens above, and the rail follows the window.  ``_zones``
        # is where every horizontal number in this class comes from; ``_built``
        # guards it, because Qt can deliver a resize before the children the
        # zones place exist.
        self._built = False
        self._zones = theme.highlight_zones(theme.CONTENT_W)
        self._media_id = ""
        self._title = ""
        self._meta = ""
        self._detail = None
        self._copy = None
        self._show_start_over = False
        #: ``media_id -> UserTags``-shaped answer, supplied by the page exactly
        #: as ``detail_for`` is, and for the same reason: a claim is not the
        #: library's and this module must not know the name of what holds it.
        self._tags_for = None
        self._claims = {}
        #: ``media_id -> bool``, supplied by the page the same way, and for the
        #: third time the same reason: the log is a file this module may not
        #: name (§14).
        self._logged_for = None
        #: ``(media_id, file_ids) -> StillSource | None``, the fourth seam of
        #: the same shape.  ``stills`` is imported here but ``library`` is not,
        #: so WHICH file a title's frames come out of has to arrive as a
        #: callable — and that is the right place for it anyway: the rule (the
        #: bubble's copy, and for a series its first episode) is the same one
        #: WATCH uses, so it belongs beside WATCH's own lookup and not here.
        self._strip_source_for = None
        #: ``media_id -> TitleDetail``, for the one moment the band's facts
        #: change under it: the crop labels were swapped (§9.7d).
        self._detail_for = None
        #: The picker's selection, **panel-local and forgotten on close**.
        #: ``_season`` is a real season number; ``_episode`` is an index into
        #: that season's packed list.  Keeping it here rather than in
        #: ``UserProfile`` is the point: remembering it would make it profile
        #: data, with a ``profiles.json`` migration and a per-account lifetime,
        #: for a convenience nobody asked for.  Deterministic beats sticky —
        #: you always know what WATCH will play without reading the pill.
        self._season = None
        self._episode = -1

        self.still = StillStrip(self)
        self.still.move(theme.HL_STILL_X, theme.HL_PAD)
        # The band owns the cutter because the band knows when it opens, when
        # it is refilled and when a bubble changes — which is the complete list
        # of things that start or abandon a run.  This does not breach "the
        # panel emits intents and never writes": what it writes is a cache
        # that regenerates itself, not a fact about the user.
        self.strip_cutter = stills.StripCutter(self)
        self.strip_cutter.slot_ready.connect(self._on_strip_slot)
        self.strip_cutter.finished.connect(self._on_strip_finished)
        self.still.still_binned.connect(self._bin_still)

        self._bubbles = []
        self._rows = []

        self.watch = HexButton("Watch", "play", theme.RESUME_PILL_W,
                               theme.SHAPE_ACTION, self, accent=True)
        self.start_over = HexButton("Start over", "rewind",
                                    theme.STARTOVER_PILL_W,
                                    theme.SHAPE_ACTION, self)
        self.add = WatchlistDiamond(self)
        # The open zone's TOP.  The season and episode controls take
        # its bottom 108 (``HL_PICK_Y`` 72) and this takes the 44 above
        # them, level with the title, so the two never negotiate.
        self.logged = LoggedButton(parent=self)
        # The identity column's top row, right-aligned to its 500.  It is with
        # the library's own claims because that is what it edits — and it is
        # NOT beside ``Logged``, which is per-account (§8.13).
        # The open zone's bottom 108: two pills, level with WATCH.
        # **No glyph on either.**  `SEASON 2` and `EPISODE 7` are already
        # specific, and the obvious thing to reach for — a downward chevron —
        # is the wrong one: `IconDiamondButton` already paints a chevron at the
        # ends of every rail, where it means SCROLL.  One on a hexagon here
        # would say "this pages sideways".  Opening a flyout marks the pill
        # `active`, which is what that state is for.
        self.season = HexButton("Season", None, theme.HL_PICK_W,
                                theme.SHAPE_ACTION, self)
        self.episode = HexButton("Episode", None, theme.HL_PICK_W,
                                 theme.SHAPE_ACTION, self)
        self.season_menu = SeasonMenu(self)
        self.episode_grid = EpisodeGrid(self)
        self.season.clicked.connect(self._toggle_season_menu)
        self.episode.clicked.connect(self._toggle_episode_grid)
        self.season_menu.row_clicked.connect(self._on_season_row)
        self.episode_grid.episode_chosen.connect(self._on_episode_cell)

        self.modify = ModifyMark(self)
        self.more_menu = MoreMenu(self)
        self.modify_menu = ModifyMenu(self)
        self.modify.clicked.connect(self._toggle_more_menu)
        self.more_menu.row_clicked.connect(self._on_more_row)
        self.modify_menu.row_clicked.connect(self._on_modify_row)
        self.watch.clicked.connect(
            lambda: self.watch_requested.emit(self._media_id,
                                              self.play_form()))
        self.start_over.clicked.connect(
            lambda: self.start_over_requested.emit(self._media_id,
                                                   self.play_form()))
        self.add.clicked.connect(
            lambda: self.watchlist_toggled.emit(self._media_id))
        self.logged.clicked.connect(
            lambda: self.log_entry_requested.emit(self._media_id))

        self._built = True
        self._apply_zones()
        self.hide()

    # ------------------------------------------------------------------ data
    def media_id(self) -> str:
        return self._media_id

    def selected_copy(self):
        return self._copy

    def play_form(self):
        """The bubble's form narrowed to the picker's episode — what WATCH
        and Start over carry up (``PlayForm``)."""
        chosen = self.selected_episode()
        return PlayForm(
            file_ids=tuple(getattr(self._copy, "file_ids", ()) or ()),
            episode_file_id=int(chosen[3]) if chosen is not None else None)

    def resumed_here(self) -> bool:
        """Is the band's subject the thing the profile is part-way through?
        A film with a position, or a series whose picker sits on the
        resumed episode.  This — not ``resume_s`` alone — is what WATCH
        reads "Resume" from, so the pill and the verb never disagree."""
        detail = self._detail
        if detail is None or detail.resume_s <= 0:
            return False
        chosen = self.selected_episode()
        if chosen is None:
            return True
        return detail.resume_file_id is not None and \
            detail.same_episode(chosen[3], detail.resume_file_id)

    def set_tags_for(self, tags_for):
        """Late-bind what answers "what does the household say about this".

        A **callable**, for ``detail_for``'s reason: a claim belongs to a file
        this module must not know the name of, and a row filled from a fixture
        has to work with none at all.
        """
        self._tags_for = tags_for

    def set_logged_for(self, logged_for):
        """Late-bind what answers "has this title got a log entry".

        A **callable**, and ``set_tags_for``'s shape rather than
        ``set_watchlist``'s frozenset — the difference is a paint path.  The
        watchlist is a set because ``in_watchlist`` is a linear scan asked
        about every tile in the row on every profile write; this is asked about
        **one** title, when the band opens, and ``UserLog.is_logged`` is a dict
        lookup.  A set of every logged id would be the wrong shape and the
        wrong cost.

        It is a callable and not a ``UserLog`` for the module docstring's
        reason: this file learns the name of no data class, so a band filled
        from a fixture works with none at all.
        """
        self._logged_for = logged_for

    def claims(self) -> dict:
        return dict(self._claims)

    def set_logged_state(self, on: bool):
        """Re-read the ``Logged`` mark without refilling the band — §19.2.

        **The second caller of ``LoggedButton.set_on``, and the mark would be
        wrong without it for exactly the reason the diamond below was.**
        ``set_content`` is the other, and it runs when the band OPENS; so on a
        page that does not rebuild its rails, writing an entry from the popup
        would reach the file and leave the mark hollow over a title that now
        has one.  ``set_watchlist_state`` is the same lesson learned once
        already, which is why this method exists before the bug does.

        Called from ``log_changed`` coming back and never from the press.
        """
        self.logged.set_on(bool(on))

    def _refresh_logged(self):
        """Ask the callable about the open title and set the mark from it."""
        answer = False
        if self._logged_for is not None and self._media_id:
            answer = bool(self._logged_for(self._media_id))
        self.set_logged_state(answer)

    def set_watchlist_state(self, on: bool):
        """Re-read the diamond without refilling the band — §9.12.

        **The second caller of ``WatchlistDiamond.set_on``, and the band was
        broken without it.**  ``set_content`` is the other, and it runs when
        the band OPENS; so on a page that does not rebuild its rails, pressing
        the ``+`` wrote the profile and changed nothing on screen, because
        nothing re-read.  The diamond sat hollow over a title that was saved.

        This is still §10.4 without exception: it is called from
        ``profile_changed`` coming back, never from the click.  Flipping the
        diamond in the click handler is the shortcut this method exists to
        avoid needing.
        """
        self.add.set_on(bool(on))

    # --------------------------------------------------------------- modify
    def _refresh_tags(self):
        """Re-read the claims and repaint the mark and the menu from them.

        **Called from the signal coming back, never from the click** — §10.4's
        rule, the one the watchlist diamond had to obey first.  A control that
        flipped itself would be claiming a write that may not have happened.
        """
        answer = None
        if self._tags_for is not None and self._media_id:
            answer = self._tags_for(self._media_id)
        self._claims = dict(getattr(answer, "claims", None) or {})
        rows = list(getattr(answer, "rows", None) or ())
        self.modify.set_on(bool(self._claims))
        self.modify_menu.set_rows(rows)
        self.modify_menu.set_marks({k for k, v in self._claims.items()
                                    if v == 1})
        if not rows:
            self._close_modify_menu()

    def _toggle_more_menu(self):
        """The mark's own press — level one.

        **It opens whatever is not already open and closes everything
        otherwise**, so the hexes are one control with two states however deep
        the user got.  A press while the claims list is up shuts the pair
        rather than stepping back to the more menu: the mark is not a Back
        button, and a control that means *close* sometimes and *up one level*
        other times is two controls wearing one glyph.
        """
        if self.more_menu.isVisible() or self.modify_menu.isVisible():
            self._close_modify_menu()
            return
        # §24.  The ride stops here and not on hover alone: the hexes are in
        # the identity zone, so the cursor has already left the picture by the
        # time this runs, and a strip that advanced on the way would put a
        # different frame under *Use as tile picture* than the one that made
        # you reach for it.
        self.still.set_held(True)
        self.more_menu.move(self._zones.modify_menu_x, theme.HL_PAD)
        self.more_menu.show()
        self.more_menu.raise_()
        self.modify.set_open(True)

    def _on_more_row(self, key: str):
        """A row of the more menu — §9.7.

        ``Overwrite`` steps down to the claims list **in the same place**, so
        the second level replaces the first rather than cascading sideways;
        there is no room beside it (``MOD_MENU_X`` is 584 and the band's
        content starts at 350) and a cascade would be the diagonal mouse travel
        §9.4's Filter menu already pays for.

        ``Multi play`` is live and does nothing — see ``MoreMenu``.

        ``Use as tile picture`` leaves the menu, because it is a decision
        rather than a setting: there is nothing to toggle a second time.
        """
        if key == MORE_TILE_PICTURE_KEY:
            source, at_s, frame = self._current_moment()
            self._close_modify_menu()
            if source is not None and frame:
                self.picture_chosen.emit(self._media_id, source.file_id,
                                         at_s, frame)
            return
        if key == MORE_VERSION_SWAP_KEY:
            self._close_modify_menu()
            self.version_requested.emit(self._media_id, VERSION_SWAP_KEY)
            self._reload_versions()
            return
        if key != MORE_OVERWRITE_KEY:
            return
        self.more_menu.hide()
        self._open_modify_menu()

    def _current_moment(self):
        """``(source, seconds, path)`` for the frame on screen.

        **The mark, never the slot number**, and this is the defect the whole
        feature turns on.  A slot is a filename: the bin redraws its mark and
        `_invalidate_if_stale` re-cuts all five when the recipe moves, so
        ``3.jpg`` is a different second tomorrow.  Recording the slot would
        give a title a picture that silently changed the next time anybody
        opened its band, with nothing failing and nothing to grep for.

        The marks are read out of ``strip.json``, which is where `bin_slot`
        writes them, and fall back to `HL_STRIP_MARKS` for a book written
        before the file grew its two lists.
        """
        source = self._strip_source()
        slot = self.still.current_slot()
        if source is None or not slot:
            return None, 0.0, ""
        duration_s = float(source.duration_s or 0.0)
        if duration_s <= 0:
            return None, 0.0, ""
        book = stills.read_strip_book(source.strip_json_at())
        marks = book.get("strip_marks_live") or theme.HL_STRIP_MARKS
        if slot - 1 >= len(marks):
            return None, 0.0, ""
        frames = self.still.stills()
        index = self.still.current()
        frame = frames[index] if 0 <= index < len(frames) else ""
        return source, float(marks[slot - 1]) * duration_s, frame

    def _open_modify_menu(self):
        if not self.modify_menu.rows():
            return
        # Top edge level with the mark's, opening LEFTWARD.  Both are §8.13's
        # numbers: 196 of menu only fits starting at HL_PAD, and a flyout that
        # covered the control that opened it is the one thing the header
        # flyouts never do.
        self.still.set_held(True)
        self.modify_menu.move(self._zones.modify_menu_x, theme.HL_PAD)
        self.modify_menu.show()
        self.modify_menu.raise_()
        self.modify.set_open(True)

    def _close_modify_menu(self):
        """Both levels, and the name is kept because both callers mean *shut
        whatever the mark opened* — ``close_flyouts`` and the mark itself."""
        self.more_menu.hide()
        self.modify_menu.hide()
        self.modify.set_open(False)
        self.still.set_held(False)

    def _on_modify_row(self, key: str):
        """A row was pressed.  Ask, and change nothing here.

        More… leaves the band entirely; every other row is a claim, and the
        value sent is the opposite of what is marked now.  The menu **stays
        open** so a second tag can be set without reopening it — and if the
        title leaves the page as a result, the band goes with it, which is the
        receipt for what just happened.
        """
        if key == user_tags.MORE_KEY:
            self._close_modify_menu()
            self.tags_requested.emit(self._media_id)
            return
        self.tag_toggled.emit(self._media_id, key,
                              self._claims.get(key) != 1)

    def set_content(self, item, detail=None):
        """Fill the band from one tile's item, plus the library's detail if the
        page could get one.

        ``detail`` is **allowed to be None**, and the reason for that changed on
        2026-08-24.  It used to be that §8 kept a watchlist ``MediaRef`` the
        library did not recognise and called that the ordinary case; §9.7's "no
        unowned anything" ended it, and ``Library.hydrate_rail`` now drops those
        refs, so no rail can open a band on one.

        What remains is narrower and still real: a page whose rows were built
        before it had a library passes no ``detail_for`` at all.  So this stays
        a supported state rather than an error path — the title, the wash and
        the tile's own meta line are said, the bubbles are absent, and WATCH is
        disabled rather than lying about being able to play something.
        """
        self._detail = detail
        self._media_id = getattr(item, "media_id", "") if item else ""
        self._title = getattr(item, "title_text", "") if item else ""
        # The picker first, because the meta line's head is the episode it
        # settles on and the strip cuts out of that episode's file.
        self._reset_picker(detail)
        self._meta = (self._meta_now() if detail is not None
                      else (getattr(item, "meta_text", "") if item else ""))
        self.still.set_wash_index(getattr(item, "wash_index", 0) if item else 0)
        self.still.set_stills(())

        self._copy = self._first_copy(detail)
        self._rebuild_bubbles()
        self.more_menu.set_swappable(self._has_crops(detail))
        self._rebuild_rows(detail)

        self._relabel_actions()
        self.add.set_on(bool(detail is not None and detail.in_watchlist))
        # The Logged mark, from the log and never from the library: a title the
        # library does not hold can still have been written about (§17.1's
        # manual entries are the extreme case), so this is asked about the id
        # rather than read off ``detail``.
        self._refresh_logged()
        # A band refilled with a different title must not keep the previous
        # one's menu up: the rows would be right and the subject wrong.  The
        # picker is closed by ``_reset_picker`` above, for the same reason.
        self._close_modify_menu()
        self._refresh_tags()
        self._layout_actions()
        self._start_stills()
        self.update()

    # --------------------------------------------------------- the picker
    def selected_episode(self):
        """``(season, number, title, file_id)`` or ``None`` for a film."""
        if self._detail is None or self._season is None:
            return None
        season = self._detail.episodes_in(self._season)
        if not (0 <= self._episode < len(season)):
            return None
        row = season[self._episode]
        # §9.7d: the row is the episode, and the bubble says which of its
        # files.  Same number and name either way.
        file_ids = getattr(self._copy, "file_ids", ()) or ()
        if self._detail.versions and file_ids:
            return row[:3] + (self._detail.file_in(row[3], file_ids),)
        return row

    @staticmethod
    def _first_copy(detail):
        """The bubble a band opens on: the version this account chose, and
        otherwise the leading one, as ever."""
        if detail is None or not detail.copies:
            return None
        if detail.versions:
            return detail.copy_to_open(detail.resume_file_id)
        return detail.copies[0]

    @staticmethod
    def _has_crops(detail) -> bool:
        return any(key.split("|")[0]
                   for named in (detail.versions.values() if detail else ())
                   for key in named)

    def set_detail_for(self, detail_for):
        self._detail_for = detail_for

    def _reload_versions(self):
        """The crop labels were swapped: re-read, and stay on the episode."""
        detail = (self._detail_for(self._media_id)
                  if self._detail_for is not None else None)
        if detail is None:
            return
        self._detail = detail
        self._copy = self._first_copy(detail)
        self._after_episode_change()

    def _reset_picker(self, detail):
        """Point the picker at the lowest-numbered owned episode of the lowest
        owned season, and show or hide the two pills.

        **It resets on every open and is never written anywhere.**  §9.7 settled
        that deliberately: the alternative makes it profile data, and the whole
        value of resetting is that WATCH's subject is knowable without reading
        the pill.
        """
        episodes = getattr(detail, "episodes", ()) if detail is not None else ()
        first = detail.first_episode() if detail is not None else None
        self._season = first[0] if first else None
        self._episode = 0 if first else -1
        # 2026-09-07: the episode the profile is up to wins over the first
        # — "the current episode", the owner's words.  Still never written
        # anywhere: the profile's resume is the one fact this reads.
        resumed = (detail.resumed_episode() if first and detail is not None
                   and hasattr(detail, "resumed_episode") else None)
        if resumed is not None:
            season = detail.episodes_in(resumed[0])
            if resumed in season:
                self._season = resumed[0]
                self._episode = season.index(resumed)
        showing = bool(episodes)
        self.season.setVisible(showing)
        self.episode.setVisible(showing)
        self._close_picker()
        if showing:
            self._relabel_picker()

    def _relabel_picker(self):
        chosen = self.selected_episode()
        self.season.set_label("Season %d" % self._season
                              if self._season is not None else "Season")
        self.episode.set_label("Episode %d" % chosen[1] if chosen
                               else "Episode")

    def _close_picker(self):
        self.season_menu.hide()
        self.episode_grid.hide()
        self.season.set_active(False)
        self.episode.set_active(False)

    def _toggle_season_menu(self):
        if self.season_menu.isVisible():
            self._close_picker()
            return
        if self._detail is None:
            return
        seasons = self._detail.seasons()
        if not seasons:
            return
        self._close_picker()
        self.season_menu.set_rows([(str(s), "Season %d" % s) for s in seasons])
        self.season_menu.set_max_height(theme.PICK_MENU_MAX_H)
        self.season_menu.move(self._zones.season_menu_x, theme.HL_PAD)
        self.season_menu.show()
        self.season_menu.raise_()
        self.season.set_active(True)

    def _toggle_episode_grid(self):
        if self.episode_grid.isVisible():
            self._close_picker()
            return
        if self._detail is None or self._season is None:
            return
        self._close_picker()
        self.episode_grid.set_episodes(
            self._detail.episodes_in(self._season), self._episode)
        self.episode_grid.move(self._zones.episode_menu_x, theme.HL_PAD)
        self.episode_grid.show()
        self.episode_grid.raise_()
        self.episode.set_active(True)

    def _on_season_row(self, key: str):
        """A season was picked.  **The episode resets to that season's first**,
        because an index into the old season means nothing in the new one — and
        silently keeping the number would play episode 7 of a season that has
        four."""
        try:
            season = int(key)
        except (TypeError, ValueError):
            return
        self._close_picker()
        if season == self._season:
            return
        self._season = season
        self._episode = 0
        self._after_episode_change()

    def _on_episode_cell(self, index: int):
        self._close_picker()
        if index == self._episode:
            return
        self._episode = int(index)
        self._after_episode_change()

    def _after_episode_change(self):
        """One episode replaced another: relabel, re-cut, and re-say the line.

        The strip goes back to the wash first because the frames on screen are
        the *previous* episode's — leaving them up while the new ones cut would
        show one episode's pictures under another's name.
        """
        self._relabel_picker()
        if self._detail is not None and self._detail.versions:
            self._rebuild_bubbles()
        self._relabel_actions()
        self._layout_actions()
        self._meta = self._meta_now()
        self.still.set_stills(())
        self._start_stills()
        self.update()

    def _meta_now(self) -> str:
        if self._detail is None:
            return self._meta
        chosen = self.selected_episode()
        return self._detail.meta_line(
            (chosen[0], chosen[1], chosen[2]) if chosen else None)

    # ---------------------------------------------------------- the strip
    def set_strip_source_for(self, strip_source_for):
        """Late-bind what answers "which file are this title's frames from".

        ``set_tags_for``'s shape for the fourth time.  Called with the band
        already open — a page that gets its library after its rows do — it
        starts the cut that could not run before.
        """
        self._strip_source_for = strip_source_for
        if self.isVisible():
            self._start_stills()

    def _strip_source(self):
        """Which file this band's frames come out of, or ``None``.

        Lifted out of ``_start_stills`` when the bin arrived: two callers now
        need the same answer, and asking twice by two routes is how the strip
        layer's own worst bug happened — a time validated against one copy and
        opened against another (§3).
        """
        if self._strip_source_for is None or not self._media_id:
            return None
        # **The episode narrows the copy, and the order matters.**  The bubble
        # chooses a FORM and may stand for sixty files; the picker chooses one
        # of them.  Passing the chosen file alone would ignore the bubble on a
        # series that has two encodes of the same episode, so the bubble's ids
        # are the filter and the picker's file is the pick within it.
        file_ids = getattr(self._copy, "file_ids", ()) or ()
        chosen = self.selected_episode()
        if chosen is not None:
            narrowed = tuple(f for f in file_ids if f == chosen[3])
            file_ids = narrowed or (chosen[3],)
        try:
            return self._strip_source_for(self._media_id, file_ids)
        except Exception:
            return None

    def _start_stills(self):
        """Begin (or abandon) the five cuts for whatever the band now shows.

        Called on every open, every refill and every bubble change, and each of
        those first CANCELS — a run whose answer would land in a band that has
        moved on is worse than no run, because ``add_still`` cannot tell that
        the frame belongs to the previous title.
        """
        self.strip_cutter.cancel()
        self.still.set_bin_live(False)
        source = self._strip_source()
        if source is None:
            return
        self.strip_cutter.start(source, theme.HL_STRIP_MARKS,
                                search=theme.HL_STRIP_SEARCH,
                                cut_w=theme.HL_STILL_CUT_W,
                                quality=theme.HL_STRIP_QUALITY)

    def _on_strip_slot(self, index: int, path: str):
        # The SLOT, not the position: a strip whose third cut failed compacts,
        # and the bin has to be able to name the moment it is throwing away.
        self.still.add_still(path, slot=index + 1)

    def _on_strip_finished(self, _paths):
        """The run is over, so the bin may be offered.

        **The control is not painted while the cutter is going**, because
        `StripCutter` drives one `StillCutter` in sequence and a re-cut fired
        mid-run would have to cancel the rest or queue behind it.  Refusing by
        not drawing is the honest version — there is nothing to press rather
        than a press that does nothing.
        """
        self.still.set_bin_live(True)

    def _bin_still(self, slot: int):
        """Throw this frame away and cut another — §9.7, 2026-08-25.

        **The panel asks; `stills.py` deletes.**  Every unlink in the app is
        that module's, and this one is no exception: it removes a cache file
        that regenerates itself, not a fact about the user, which is the same
        exception the strip cutter already runs under.

        The frame leaves at once and the slot comes back a second or so later:
        `bin_slot` writes the new moment into the book, and starting the run
        again re-cuts **only** the slot whose mark changed.  The slots BEFORE
        it are cache hits and land synchronously, inside this call; the binned
        slot and every slot after it land later, because the cutter runs the
        five in order and waits on the one with no file.  ``select_slot`` is
        therefore asked for a slot that is not there yet, and it parks on it —
        wash, bar at that segment, ride held — until ``add_still`` brings the
        frame.  Selecting first and finding the slot missing was the bug: it
        returned False and the strip showed the first frame.

        A refusal — no length, a window with nothing left in it, or a run
        already going — leaves everything exactly as it was.
        """
        source = self._strip_source()
        if source is None or not slot:
            return
        # Read the moment BEFORE it is replaced: `bin_slot` returns the NEW
        # mark, and what has to be refused is the old one.  §24 keeps the
        # refusal on the record side rather than in ``strip.json``, so that
        # clearing the picture cache does not hand back a frame the household
        # has already thrown away — which is what happens today.
        _book = stills.read_strip_book(source.strip_json_at())
        _live = _book.get("strip_marks_live") or theme.HL_STRIP_MARKS
        _old = (float(_live[slot - 1]) * float(source.duration_s or 0.0)
                if slot - 1 < len(_live) else 0.0)
        mark = self.strip_cutter.bin_slot(
            source, slot, theme.HL_STRIP_MARKS,
            search=theme.HL_STRIP_SEARCH, cut_w=theme.HL_STILL_CUT_W,
            quality=theme.HL_STRIP_QUALITY)
        if not mark:
            return
        self.still.set_stills(())
        self._start_stills()
        self.still.select_slot(slot)
        if _old and self._media_id:
            self.picture_discarded.emit(self._media_id, source.file_id, _old)

    def close_flyouts(self):
        """Everything the band can have open, shut.  ``TileRow`` calls this on
        close — a flyout is a child of the band and would otherwise be hidden
        with it and reappear, still open, on the next title."""
        self._close_modify_menu()
        self._close_picker()

    def stop_stills(self):
        """The band closed.  ``TileRow`` calls this, because nothing else knows
        that a hidden band is a run nobody is waiting for.

        **The ride stops here too, and it has to be said out loud**: a hidden
        widget's ``QTimer`` goes on firing, so "not visible" is not "not
        running". Same class of bug as a strip run outliving its band, one
        layer up.
        """
        self.strip_cutter.cancel()
        self.still.stop_ride()
        self.still.set_bin_live(False)

    def _bubble_copies(self) -> tuple:
        """The bubbles for what the picker is on.

        Every form of the title, except on a title with versions (§9.7d):
        there an episode shows the versions IT has, and an episode with one
        file shows that file's plain form — ``1080p`` and no crop, because
        there is nothing to choose.
        """
        detail = self._detail
        if detail is None:
            return ()
        chosen = self.selected_episode()
        if not detail.versions or chosen is None:
            return detail.copies
        named = detail.versions.get(chosen[3])
        if named:
            return tuple(c for c in detail.copies if c.version_key in named)
        text = detail.plain_labels.get(chosen[3])
        return (replace(self._copy, version_label=text),) if text else ()

    def _is_on(self, copy) -> bool:
        """Is this bubble what WATCH would open?  By the FILE on a title with
        versions: the chosen version may not exist for this episode, and then
        the bubble of the one standing in for it is the lit one."""
        chosen = self.selected_episode()
        if self._detail is None or not self._detail.versions \
                or chosen is None:
            return copy is self._copy
        named = self._detail.versions.get(chosen[3])
        return named is None or named.get(copy.version_key) == chosen[3]

    def _rebuild_bubbles(self, copies=None):
        for b in self._bubbles:
            b.setParent(None)
            b.deleteLater()
        self._bubbles = []
        x = theme.HL_INFO_X
        copies = self._bubble_copies() if copies is None else copies
        # Three version labels at full padding run into the credits column at
        # the reference width (§9.7d), so a row that would not fit is drawn
        # with less air inside each bubble.  The words are never cut.
        width = sum(text_width(c.label(), theme.T_MICRO)
                    + 2 * (theme.HL_BUBBLE_PAD + theme.HL_BUBBLE_NOTCH)
                    for c in copies) + theme.HL_BUBBLE_GAP * (len(copies) - 1)
        room = self._zones.credit_x - theme.HL_GUTTER - x
        pad = theme.HL_BUBBLE_PAD if width <= room else theme.SP_XS
        for copy in copies:
            b = FormatBubble(copy.label(), self, pad)
            b.move(x, theme.HL_PAD + theme.HL_BUBBLE_HIT_TOP)
            b.set_selected(self._is_on(copy))
            # ``_=False`` sinks ``clicked``'s ``checked`` bool.  Without it
            # Qt hands that bool to ``c`` and ``_choose(False)`` poisons
            # ``_copy`` -- the swap did nothing on screen and WATCH silently
            # fell back to the most capable copy (found 2026-09-25).
            b.clicked.connect(lambda _=False, c=copy: self._choose(c))
            b.show()
            self._bubbles.append(b)
            x += b.width() + theme.HL_BUBBLE_GAP

    def _choose(self, copy):
        """Selecting a form chooses what WATCH opens **and which copy the
        frames come out of**.  Panel-local: no signal.

        The strip re-cuts because the cache is keyed by ``file_id`` — pick the
        4K bubble and its five frames are a different file's, already on disk
        if this copy has been looked at before, so switching back and forth is
        instant after the first time.
        """
        # The second half is §9.7d's lone bubble, which is a label and not a
        # choice: it must not become the version the next episode opens on.
        detail = self._detail
        if copy is self._copy or (detail is not None and detail.versions
                                  and copy not in detail.copies):
            return
        self._copy = copy
        for b in self._bubbles:
            b.set_selected(b.label() == copy.label())
        if copy.version_key:
            self.version_requested.emit(self._media_id, copy.version_key)
        self.still.set_stills(())
        self._start_stills()

    def _rebuild_rows(self, detail):
        """Zone three: four people, and **only** people.

        Language used to hold the first row, and it was filler for an empty
        column — it cost a cast row on every open.  It moved to the end of the
        meta line, where it elides first, which is the right hierarchy for the
        least load-bearing thing on that line (``TitleDetail.meta_line``).

        **The ordering lives in ``Library.credits_rows``, not here.**  It is a
        pure function of the snapshotted principals, this module reads no data
        layer, and the six edge cases it settles are worth testing without a
        widget in the way.  What arrives is already at most four
        ``(name, label, nconst)`` triples, in the order they go down the column.

        **Nobody at all draws an EMPTY column** — no placeholder, no "no cast
        listed".  A library built before ``matched_title_person`` existed is
        exactly that case, and it is the common one until Match is re-run; an
        empty column is honest, and the band still reads.
        """
        for r in self._rows:
            r.setParent(None)
            r.deleteLater()
        self._rows = []
        entries = list(getattr(detail, "credits", None) or ()) if (
            detail is not None) else []
        for i, (value, label, key) in enumerate(entries[:theme.HL_ROWS]):
            row = CreditRow(value, label, key, self)
            row.move(self._zones.credit_x,
                     theme.HL_PAD + i * theme.HL_ROW_H)
            row.activated.connect(self.person_requested)
            row.show()
            self._rows.append(row)

    # ------------------------------------------------------------- the zones
    def zones(self) -> theme.HighlightZones:
        """Where this panel's four columns currently are."""
        return self._zones

    def _apply_zones(self):
        """Re-place everything the panel's WIDTH decides — §8.10.

        The still and the identity column are left-anchored and never move.
        Everything else does: the credits column and the open zone anchor to
        the right edge, the Modify mark rides the identity column's right end,
        and all four flyouts anchor to one edge or the other.  A flyout left at
        its reference x in a wider band detaches from the control that opened
        it and lands over the credits — which is why the visible ones are moved
        here rather than only where they are opened.

        Moves children only.  Nothing here may resize the panel: this runs from
        ``resizeEvent`` and a computed-from-self geometry would recurse.
        """
        if not self._built:
            return
        z = theme.highlight_zones(self.width())
        self._zones = z
        self.logged.move(z.pick_x, theme.HL_PAD + theme.LOGGED_Y)
        self.season.move(z.pick_x, theme.HL_PAD + theme.HL_PICK_Y)
        self.episode.move(z.pick_x,
                          theme.HL_PAD + theme.HL_PICK_Y
                          + theme.SHAPE_ACTION + theme.HL_PICK_GAP)
        self.modify.move(z.modify_x, theme.HL_PAD)
        for i, row in enumerate(self._rows):
            row.move(z.credit_x, theme.HL_PAD + i * theme.HL_ROW_H)
        for panel_, x in ((self.more_menu, z.modify_menu_x),
                          (self.modify_menu, z.modify_menu_x),
                          (self.season_menu, z.season_menu_x),
                          (self.episode_grid, z.episode_menu_x)):
            if panel_.isVisible():
                panel_.move(x, theme.HL_PAD)
        self.update()

    def set_band_width(self, width: int) -> None:
        """Size the panel and re-place its columns — the row's one seam in.

        **Not ``setGeometry`` alone.**  A hidden widget banks its resize event
        (``WA_PendingResizeEvent``) instead of being sent one, and this panel
        is hidden whenever the band is shut — which is when a row is built and
        when most resizes arrive.  Left to ``resizeEvent`` the zones stayed at
        whatever width the panel was born with, and the open zone landed at
        x -96.
        """
        self.setGeometry(0, 0, int(width), theme.HIGHLIGHT_H)
        self._apply_zones()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_zones()

    def _relabel_actions(self):
        """WATCH's verb and Start over's presence, from the picker as much as
        the profile (``resumed_here``).  Called on every fill and on every
        episode change, because the subject moved with the pill."""
        detail = self._detail
        owned = bool(getattr(detail, "copies", ()) if detail is not None
                     else ())
        self.watch.setEnabled(owned)
        resumed = self.resumed_here()
        self.watch.set_label("Resume" if resumed else "Watch")
        # ``_show_start_over`` and not ``isVisible()``.  A child of a hidden
        # parent reports False however recently it was shown, and the band is
        # filled *before* it is shown — so laying the row out from isVisible()
        # left START OVER unmoved at the panel's origin, on top of the still.
        self._show_start_over = resumed and owned
        self.start_over.setVisible(self._show_start_over)

    def _layout_actions(self):
        y = theme.HL_PAD + theme.HL_ACTION_Y
        x = theme.HL_INFO_X
        self.watch.move(x, y)
        x += self.watch.width() + theme.SP_M
        if self._show_start_over:
            self.start_over.move(x, y)
            x += self.start_over.width() + theme.SP_M
        self.add.move(x, y)

    # --------------------------------------------------------------- painting
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(QColor(theme.SURFACE_CONTROL))
        p.drawPolygon(panel(QRectF(self.rect()), theme.MENU_CHAMFER,
                            theme.BORDER_W / 2))

        # The title is T_DISPLAY REUSED, not a new role: the resume hero's
        # title and this one are the same object doing the same job, and a
        # second big-title size is the flattening §5 warns about.  It elides at
        # HL_TITLE_W 444 — the Modify mark takes the 44 at this row's right end
        # (§8.13) — where the hero elides at 398, so this is still the app's
        # most generous title.
        draw_text(p, QRectF(theme.HL_INFO_X, theme.HL_PAD,
                            self._zones.title_w, theme.HL_TITLE_H),
                  self._title, theme.T_DISPLAY, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        draw_text(p, QRectF(theme.HL_INFO_X, theme.HL_PAD + theme.HL_META_Y,
                            self._zones.info_w, theme.HL_META_H),
                  self._meta, theme.T_MICRO, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)

        # **No "Not in your library" line, because there is no such tile.**
        # §13 carried this as an open question with two ways out — design the
        # degraded state, or stop drawing tiles the library does not hold — and
        # 2026-08-24 took the second: ``Library.hydrate_rail`` drops an
        # unrecognised ref, so no rail can open a band on one.  The line that
        # stood here was the holding answer and outlived its cause.
        #
        # ``detail`` can still be None — a page whose rows were built before it
        # had a library passes no ``detail_for`` at all — and that is a band
        # with a title, a wash, no bubbles and a disabled WATCH.  It says less;
        # it does not say something false, which is the only rule this zone
        # ever had.
        p.end()


class TitleBand(QWidget):
    """One highlight band with no rail behind it — **the whole of §9.10**.

    Search, the picker, See All and the Top 4 legend all commit a single
    ``media_id``, and this is where that id arrives.  §9.10 spent three
    paragraphs on whether stack index 2 should become a title page or a
    results page; the answer, 2026-08-25, is neither — the band already
    describes one title completely, and a page would be a second thing that
    did the same job less well.  **Index 2 stays unspent.**

    **It is a `TileRow` in every way its container cares about**, and that is
    the whole design.  ``geometry_changed``, ``highlight_opened``,
    ``is_open()``, ``close_highlight()`` and a height that grows when it opens
    are the entire interface `RailsBand.relayout` and
    ``ExplorePage._layout_rails`` use, so a page can stack this beside its
    rails without either of them learning a new shape — and the *one band at a
    time* rule, which both pages already enforce over that same interface,
    covers it for free.  It re-emits the same seven intents, so
    ``HomePage._relay_highlight`` connects it unchanged.

    **It is not a `TileRow` with the tiles hidden.**  A row's band opens on a
    tile *index* and closes when the same tile is clicked again; there is no
    tile here, and faking one would mean a rail of one title with a head and
    two chevrons pretending it could page.

    Closed it is **zero pixels tall and hidden**, so a page that has never had
    a title committed pays nothing for it — no gap above the first rail, and
    ``content_height`` unchanged.
    """

    #: The height changed — a container's cue to re-stack.  ``TileRow``'s name
    #: for the same event, so the connection is the same line.
    geometry_changed = Signal()
    #: A band opened here.  What makes the page close the rails' own.
    highlight_opened = Signal()

    watch_requested = Signal(str, object)
    start_over_requested = Signal(str, object)
    watchlist_toggled = Signal(str)
    person_requested = Signal(str)
    log_entry_requested = Signal(str)
    tag_toggled = Signal(str, str, bool)
    tags_requested = Signal(str)
    #: §24, and all three obey §9.7's rule that **the band asks and never
    #: writes**: a tile picture is a fact about the household, so it goes up to
    #: ``MainWindow`` exactly as a claim or a log entry does.  ``_bin_still``
    #: is the one place this panel touches disk, and its docstring says why —
    #: a cache that regenerates itself is not a fact about anybody.
    #: media_id, file_id, seconds, **and the frame already on disk**.  The path
    #: rides along so nothing downstream has to work out which slot that moment
    #: came from: the 608 px JPEG is right there, and a tile picture is one
    #: scale-and-save away from it with no ffmpeg at all.
    picture_chosen = Signal(str, int, float, str)
    picture_discarded = Signal(str, int, float)   # media_id, file_id, seconds
    #: §9.7d.  media_id and a ``TitleCopy.version_key`` the household just
    #: picked, or ``VERSION_SWAP_KEY`` for "these labels are backwards".
    version_requested = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        # **The band must be given a width, and forgetting that was a real
        # bug.**  A `QWidget` with no layout and no size is about 100 px, and
        # children are clipped to their parent — so the panel inside it drew
        # correctly and was then cut off at 100, which reached Ian as *"a
        # glitchy popup not the normal highlight popup"*.
        #
        # It is `resize` and not `setFixedWidth` since 2026-08-27: this band is
        # stacked as a peer of the rails and has to reach the same right edge
        # they do, and a fixed width would have clamped every `setGeometry` the
        # page sends without saying so.  `set_row_width` is the seam, the same
        # name and the same contract `TileRow` has.
        self.resize(theme.CONTENT_W, self.height())
        self.highlight = HighlightPanel(self)
        self.highlight.set_band_width(theme.CONTENT_W)
        # Relayed and not re-implemented, exactly as ``TileRow`` relays them:
        # the panel emits intents and never writes, and one more hop does not
        # change that (§9.7).
        self.highlight.watch_requested.connect(self.watch_requested)
        self.highlight.start_over_requested.connect(self.start_over_requested)
        self.highlight.watchlist_toggled.connect(self.watchlist_toggled)
        self.highlight.person_requested.connect(self.person_requested)
        self.highlight.log_entry_requested.connect(self.log_entry_requested)
        self.highlight.tag_toggled.connect(self.tag_toggled)
        self.highlight.tags_requested.connect(self.tags_requested)
        self.highlight.picture_chosen.connect(self.picture_chosen)
        self.highlight.picture_discarded.connect(self.picture_discarded)
        self.highlight.version_requested.connect(self.version_requested)
        self._open = False
        self.setFixedHeight(0)
        self.hide()

    def set_row_width(self, width: int) -> None:
        """Match the rails this band is stacked with — ``TileRow``'s seam."""
        width = int(width)
        if width <= 0:
            return
        if width != self.width():
            self.resize(width, self.height())
        self.highlight.set_band_width(width)

    # ------------------------------------------------------------- the seams
    def set_tags_for(self, tags_for):
        self.highlight.set_tags_for(tags_for)

    def set_logged_for(self, logged_for):
        self.highlight.set_logged_for(logged_for)

    def set_strip_source_for(self, strip_source_for):
        self.highlight.set_strip_source_for(strip_source_for)

    def set_watchlist(self, ids) -> None:
        """``TileRow``'s name again — a page hands every row the watchlist and
        must not have to ask which kind of row it is holding."""
        if self._open and self.highlight.media_id():
            self.highlight.set_watchlist_state(
                self.highlight.media_id() in set(ids or ()))

    def refresh_logged(self):
        if self._open:
            self.highlight._refresh_logged()

    def refresh_tags(self):
        if self._open:
            self.highlight._refresh_tags()

    # -------------------------------------------------------------- the band
    def media_id(self) -> str:
        return self.highlight.media_id() if self._open else ""

    def is_open(self) -> bool:
        return self._open

    def open_on(self, item, detail=None):
        """Show ``item``.  A second title replaces the first in place.

        **No transition, and no close-then-open.**  Committing a second title
        from the search panel while the band is up is one repaint: closing
        first would drop the height to zero, re-stack every rail below, and
        put it straight back.
        """
        if item is None:
            self.close_highlight()
            return
        was = self._open
        self._open = True
        self.highlight.set_content(item, detail)
        self.setFixedHeight(theme.HIGHLIGHT_H)
        self.show()
        self.highlight.show()
        if not was:
            self.geometry_changed.emit()
        self.highlight_opened.emit()

    def close_highlight(self):
        """Shut it, and stop everything it started.

        ``stop_stills`` for the reason ``TileRow.set_open`` calls it: a strip
        run outliving the band it was for is up to five ffmpeg processes
        nobody is waiting for.
        """
        if not self._open:
            return
        self._open = False
        self.highlight.stop_stills()
        self.highlight.close_flyouts()
        self.highlight.hide()
        self.hide()
        self.setFixedHeight(0)
        self.geometry_changed.emit()


class HeadAlternate(FacetButton):
    """A rail head's second NAME — the other list this row can show, faded.

    Not a ``TextAction``, because it is not an action on the list: it is the
    list's other title, set in the head's own ``T_SECTION`` so the two read as
    a pair of names, and pressing it swaps them.  Faded is the whole
    affordance — ``TEXT_TERTIARY`` at rest, ``TEXT_SECONDARY`` when hot — and
    there is deliberately **no underline**: an accent rule is what this app
    means by "this word does something to the list", and the head already
    spends it on ``SEE ALL``.  Focus, with no rule to recolour, is a hairline
    under the word in ``LINE_CONTROL``.
    """

    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self._label = ""
        self.set_label(label)

    def label(self) -> str:
        return self._label

    def set_label(self, label: str):
        label = label or ""
        if label == self._label:
            return
        self._label = label
        self.setAccessibleName(label)
        # Two px of slack for the tracking Qt adds after the last character,
        # as ``TextAction._fit``; exactly the head's height, so it fills it.
        self.setFixedSize(round(text_width(label, theme.T_SECTION) + 2),
                          theme.RAIL_HEAD_H)
        self.update()

    def paint_body(self, p: QPainter):
        draw_text(p, QRectF(0, 0, self.width(), self.height()), self._label,
                  theme.T_SECTION,
                  theme.TEXT_SECONDARY if self.hot else theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignVCenter)
        if self.hasFocus():
            p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.FOCUS_RING_W))
            y = self.height() - theme.FOCUS_RING_W
            p.drawLine(QPointF(0, y), QPointF(self.width() - 2, y))


class TileRow(QWidget):
    """A labelled, horizontally paged row of tiles with its own highlight band.

    Vertical arrangement, top to bottom:

        highlight band      HIGHLIGHT_H, only while open
        gap                 HIGHLIGHT_GAP, only while open
        head                RAIL_HEAD_H — bullet, name, optional text action,
                            then the rule to the right edge
        gap                 RAIL_HEAD_GAP
        track               RAIL_TRACK_H — tiles, clipped; end controls beside

    The row's height therefore changes when the band opens, which is the whole
    mechanism: the parent re-lays-out and everything below moves down.
    """

    tile_clicked = Signal(int)          # index within this row
    highlight_opened = Signal()         # so a page can close the other rows'
    geometry_changed = Signal()         # height changed; parent must re-lay-out
    # The head can carry TWO text actions and the names are POSITIONAL on
    # purpose.  This class is shared with Explore's nine rails and must not
    # learn what "see all" DOES — a semantic name here would be the row
    # knowing what one of its pages does with it.  ``SEE_ALL_ACTION`` above
    # is the phrase the row paints, not the meaning: the row emits, and which
    # popup opens is the page's.  §16.3 records the rename from the single
    # ``action_clicked``.
    action_left_clicked = Signal()
    action_right_clicked = Signal()
    #: The faded second name beside the head's own (``head_alternate``) was
    #: pressed.  The row does not swap anything itself — which list it holds
    #: is the page's — it only says the other name was asked for.
    head_alternate_clicked = Signal()

    # The band's four intents, re-emitted unchanged.  A row adds nothing to
    # them and must not: it is a relay so that a page can be one too, and so
    # that MainWindow — which owns the profile and libVLC — is the only thing
    # that acts.  See ``HighlightPanel``.
    watch_requested = Signal(str, object)
    start_over_requested = Signal(str, object)
    watchlist_toggled = Signal(str)
    person_requested = Signal(str)
    log_entry_requested = Signal(str)
    tag_toggled = Signal(str, str, bool)
    tags_requested = Signal(str)
    #: §24, and all three obey §9.7's rule that **the band asks and never
    #: writes**: a tile picture is a fact about the household, so it goes up to
    #: ``MainWindow`` exactly as a claim or a log entry does.  ``_bin_still``
    #: is the one place this panel touches disk, and its docstring says why —
    #: a cache that regenerates itself is not a fact about anybody.
    #: media_id, file_id, seconds, **and the frame already on disk**.  The path
    #: rides along so nothing downstream has to work out which slot that moment
    #: came from: the 608 px JPEG is right there, and a tile picture is one
    #: scale-and-save away from it with no ffmpeg at all.
    picture_chosen = Signal(str, int, float, str)
    picture_discarded = Signal(str, int, float)   # media_id, file_id, seconds
    #: §9.7d.  media_id and a ``TitleCopy.version_key`` the household just
    #: picked, or ``VERSION_SWAP_KEY`` for "these labels are backwards".
    version_requested = Signal(str, str)

    @classmethod
    def from_rail(cls, rail, parent=None, **kwargs):
        """``TileRow.from_rail(library.rail(spec, query))``.

        The one-liner the rail system is for.  It unpacks a ``Rail`` rather than
        this class accepting one, so ``app/library.py`` stays something the
        tiles do not import — see the module docstring.

        **``head_title`` and not ``rail_title``, and the difference only shows
        on a capped rail** (§9.13).  A rail whose set exceeds ``RAIL_CAP`` is
        ranked and cut, and its head prints the true total — ``Drama · 1,683``
        over forty tiles — which is what stops the count line and the tiles
        disagreeing.  Every other rail prints its name and shows everything it
        has, so the digit appears exactly where it means something.

        **The right-hand text action does NOT follow that test, since
        2026-09-20.**  It did: a capped rail got a way into all of it and an
        uncapped one was held to have nothing to open.  That was wrong about
        what the action is for.  A track shows ``TILE_VISIBLE`` of up to
        ``RAIL_CAP`` tiles, so a full rail — capped, uncapped, or one of the
        rank-defined kinds that can never be capped — keeps most of itself
        behind its chevrons, and unrolling it into a grid is the same gesture
        whether or not a query holds more than the row does.  The count is
        about the cap; the door is about the track.  A rail short enough to
        fit its track opens a grid of the same few tiles, which is accepted
        knowingly: §9.13 already calls a 25-title page shown as one grid of
        25 correct, and a head that grew or lost its action at the seventh
        tile — or at the ninth, on a wider window — would be a rule the user
        has to learn from its absence.  So the label goes on every rail, and
        the caller may still override it (``None`` builds a head with no
        action, exactly as before).  ``Rail`` still computes the head and this
        class still does not know what a cap is — it takes a string and a
        label.
        """
        kwargs.setdefault("action_label_right", SEE_ALL_ACTION)
        return cls(rail.head_title, rail.items, parent=parent, **kwargs)

    def set_detail_for(self, detail_for):
        """Late-bind the description callable, for a row built before the page
        had a library.  Refills an open band so it cannot show a title
        described one way beside rails described another."""
        self._detail_for = detail_for
        self.highlight.set_detail_for(detail_for)
        if self.is_open():
            self._fill_highlight(self._open_index)

    def set_tags_for(self, tags_for):
        """The same seam for the claims — see ``HighlightPanel.set_tags_for``."""
        self.highlight.set_tags_for(tags_for)
        if self.is_open():
            self.highlight._refresh_tags()

    def set_logged_for(self, logged_for):
        """The same seam again — see ``HighlightPanel.set_logged_for``.

        **No page ever touches a ``HighlightPanel``**, and that is what §9.7's
        arrangement rests on: ``.highlight.`` appears only inside this module.
        So every band-level seam needs a relay here, and this is the third.
        """
        self.highlight.set_logged_for(logged_for)
        if self.is_open():
            self.highlight._refresh_logged()

    def set_strip_source_for(self, strip_source_for):
        """The same seam a fourth time — see ``HighlightPanel``.

        **No page ever touches a ``HighlightPanel``**, so every band-level seam
        needs a relay here.
        """
        self.highlight.set_strip_source_for(strip_source_for)

    def refresh_logged(self):
        """Re-ask the open band whether its title has an entry — §19.2.

        What a page calls when ``log_changed`` arrives.  Nothing on a **tile**
        shows the log, so unlike ``set_watchlist`` this touches no tile and
        takes no id set: one open band, one question, one indexed lookup.
        """
        if self.is_open():
            self.highlight._refresh_logged()

    def refresh_tags(self):
        """Repaint the open band's Modify mark and menu from the file.

        What a page calls when a **plain** tag changed: nothing about the query
        moved, so rebuilding the rails would throw the band away to redraw one
        diamond.  A shadow tag is the other case and the page rebuilds instead
        — which is how a title tagged Adult leaves the page under the cursor.
        """
        if self.is_open():
            self.highlight._refresh_tags()

    def refresh_detail(self):
        """Re-read the open band's **library** facts, leaving the rail standing.

        A different job from ``refresh_tags``, which repaints a diamond.  This
        asks the library to describe the title again, and it is what a claim on
        an IMDb genre needs: the band's meta line prints the first three genres,
        so a page that redrew only the mark would leave that line stating the
        catalogue's answer directly under the control that had just changed it.

        Not needed on ``ExplorePage``, which rebuilds every rail for the same
        claim — a genre decides which rail a title belongs in, so there the
        whole page is the answer.  ``HomePage`` has no genre rails to rebuild
        and would otherwise have no way to show the change at all.
        """
        if self.is_open():
            self._fill_highlight(self._open_index)

    def __init__(self, title: str, items, parent=None,
                 action_label_left: str = None,
                 action_label_right: str = None,
                 progress_values=None, detail_for=None, tags_for=None,
                 head_alternate: str = None):
        super().__init__(parent)
        self._title = title
        self._offset = 0                # px the strip is scrolled left by
        self._open_index = -1
        # ``media_id -> TitleDetail``, supplied by the page.  A **callable**
        # and not a ``Library``, for the reason in the module docstring: a rail
        # filled from the library, the profile, a search or a fixture is the
        # same row, and the moment this class knows the name of the thing that
        # answers, there is a data layer inside it.  It is also what lets the
        # page fold in the two facts the library cannot know — whether the
        # title is on the watchlist and how far in you are.
        self._detail_for = detail_for
        #: The live rail metrics — ``theme.rail_metrics(self.width())``, kept
        #: here because ``max_offset`` and ``page`` are asked for them between
        #: relayouts.  Seeded at the reference width; ``_relayout`` owns them.
        self._track_w = theme.RAIL_TRACK_W_REF
        self._count = theme.TILE_VISIBLE
        self._pitch = theme.TILE_PITCH

        # ``resize`` and NOT ``setFixedWidth``.  The row is as wide as the page
        # gives it (§8.5) and a fixed width sets the MAXIMUM too, so every
        # ``setGeometry`` the page sent would be clamped back to 1360 in
        # silence — which is exactly the bug the player's scrub band had.
        self.resize(theme.CONTENT_W, theme.RAIL_ROW_H)

        self.highlight = HighlightPanel(self)
        self.highlight.watch_requested.connect(self.watch_requested)
        self.highlight.start_over_requested.connect(self.start_over_requested)
        self.highlight.watchlist_toggled.connect(self.watchlist_toggled)
        self.highlight.person_requested.connect(self.person_requested)
        self.highlight.log_entry_requested.connect(
            self.log_entry_requested)
        self.highlight.tag_toggled.connect(self.tag_toggled)
        self.highlight.tags_requested.connect(self.tags_requested)
        self.highlight.picture_chosen.connect(self.picture_chosen)
        self.highlight.picture_discarded.connect(self.picture_discarded)
        self.highlight.version_requested.connect(self.version_requested)
        self.highlight.set_tags_for(tags_for)
        self.highlight.set_detail_for(detail_for)

        # The clipped track.  Qt clips children to their parent, so a plain
        # child widget of exactly the track's size is the whole overflow
        # mechanism — no mask, no scroll area, and the eighth tile clips at the
        # edge on its own.
        self._viewport = QWidget(self)
        self._viewport.setFixedSize(self._track_w, theme.RAIL_TRACK_H)
        self._strip = QWidget(self._viewport)

        self.tiles = []
        for i, item in enumerate(items):
            t = MediaTile(i, item, self._strip,
                          progress=(progress_values[i] if progress_values
                                    else None))
            t.move(i * self._pitch, 0)
            t.clicked.connect(self._on_tile)
            self.tiles.append(t)
        self._resize_strip()

        self.prev = IconDiamondButton("left", self)
        self.next = IconDiamondButton("right", self)
        self.prev.clicked.connect(lambda: self.page(-1))
        self.next.clicked.connect(lambda: self.page(1))

        # The head's text actions — up to two, and the head is where they go.
        # ``ROUGH_UI_DEVELOPMENT.md`` §6.5 puts them after the two chevrons,
        # and they do not fit there: the track is the row's width minus exactly
        # the end gap and the two 44 px diamonds, so the TRACK already ends on
        # the row's right edge.  Making room would cost it ~96 px, and that
        # turns the last tile's ``TILE_PEEK`` 90 overhang — the only cue that
        # the rail scrolls — into 8 px.
        #
        # That argument is about the track and says nothing about the HEAD,
        # which is the row's full width and empty from the section name to the
        # right edge.  So the left action sits SP_M after the name and the right
        # action ends ON that edge, where it lands on the same x as the ``next``
        # in the row below — which is what makes an action at the far right
        # read as belonging to this row rather than floating above it.  The
        # rule then runs between whatever is there.  A row given neither label
        # is unchanged — a fixture's, today; until 2026-09-20 it was every
        # uncapped rail on Explore, and ``from_rail`` says why it no longer is.
        self.action_left = (TextAction(action_label_left, self)
                            if action_label_left else None)
        self.action_right = (TextAction(action_label_right, self)
                             if action_label_right else None)
        if self.action_left is not None:
            self.action_left.clicked.connect(self.action_left_clicked)
        if self.action_right is not None:
            self.action_right.clicked.connect(self.action_right_clicked)
        # The head's second name sits SP_M after the first, BEFORE any left
        # action — it is part of the name, and an action names what it acts on.
        self.head_alternate = (HeadAlternate(head_alternate, self)
                               if head_alternate else None)
        if self.head_alternate is not None:
            self.head_alternate.clicked.connect(self.head_alternate_clicked)

        self._apply_height()
        self._relayout()

    # -------------------------------------------------------------- the chip
    def set_watchlist(self, ids) -> None:
        """Hand every tile — and an open band — the account's watchlist.

        **A set of ids and not a callable, and the difference is a paint
        path.**  ``detail_for`` and ``tags_for`` are callables because they
        answer one question about one title when the band opens; this answers
        the same question about every tile in the row on every profile write,
        and ``UserProfile.in_watchlist`` is a linear scan.  A hundred tiles
        against a thousand-entry watchlist would be a hundred thousand
        comparisons per pause.  A ``frozenset`` is built once by the page and
        read in constant time here.

        It is still not a data layer: this module learns no class name, only a
        container of strings.  ``UserLog.logged_library_ids`` hands Explore the
        same shape for §9.3's Logged filter, and for the same reason.

        **The attribution used to read ``Library``, and it was wrong**: the
        library never reads user data (§17.12), and a wrong name in a docstring
        is how the next reader learns the wrong thing.  Corrected with the
        rename, 2026-08-24 (§19.1).
        """
        ids = ids or frozenset()
        for tile in self.tiles:
            tile.set_in_watchlist(
                getattr(tile.item, "media_id", "") in ids)
        # The band is the second thing that shows this fact and it must not be
        # able to disagree with the tiles beside it (§9.12).
        if self.is_open():
            self.highlight.set_watchlist_state(self.open_media_id() in ids)

    def set_pictures(self, views) -> None:
        """Hand every tile its picture — ``{media_id: stills.StillView}``.

        **``set_watchlist``'s shape, for ``set_watchlist``'s reason.**  A
        callable answers one question about one title when a band opens; this
        answers the same question about every tile in the row on every rail
        build, and Explore deals nine rows of twenty — so a per-tile callable
        would be 180 lookups a rebuild.  The page resolves once and this reads
        a dict in constant time.

        A title absent from ``views`` is handed ``None`` rather than skipped,
        which is what makes *revert to automatic* a repaint: the picture goes
        and the wash comes back with nothing else moving.
        """
        views = views or {}
        for tile in self.tiles:
            tile.set_picture(views.get(getattr(tile.item, "media_id", "")))

    def set_picture_for(self, media_id: str, view) -> None:
        """One title's picture changed.  **Not the bulk form.**

        ``set_pictures`` is a whole answer and blanks anything absent from it,
        which is right after a rail build and catastrophic for a single frame
        landing: it would clear every other tile on the page.  A queue that
        finishes one title at a time therefore needs its own door.
        """
        for tile in self.tiles:
            if getattr(tile.item, "media_id", "") == media_id:
                tile.set_picture(view)

    def items(self) -> tuple:
        """Everything this row holds, in order — not just what is visible.

        A row builds a tile for every item and shows ``TILE_VISIBLE`` of them,
        so this **is** the whole rail.  It is what the See All popup is handed,
        which is why that surface needs no second query and cannot describe a
        title differently from the row it came from (§9.12).
        """
        return tuple(t.item for t in self.tiles)

    def progress_values(self) -> tuple:
        return tuple(t.progress() for t in self.tiles)

    def pictures(self) -> dict:
        """``{media_id: StillView}`` for every tile here that has one.

        What the See All popup is handed alongside ``items()``, and for the
        same reason: the popup's pictures are the rail's own, not a second
        lookup, so the two surfaces cannot show one title two ways.
        """
        out = {}
        for t in self.tiles:
            if t.picture() is not None:
                out[getattr(t.item, "media_id", "")] = t.picture()
        return out

    def open_media_id(self) -> str:
        """Which title the open band is describing, or ``""``."""
        index = self._open_index
        if not (0 <= index < len(self.tiles)):
            return ""
        return getattr(self.tiles[index].item, "media_id", "") or ""

    # ------------------------------------------------------------- geometry
    def head_y(self) -> int:
        """Where the head sits — pushed down while the band is open."""
        return (theme.HIGHLIGHT_H + theme.HIGHLIGHT_GAP
                if self.is_open() else 0)

    def _apply_height(self):
        self.setFixedHeight(self.head_y() + theme.RAIL_ROW_H)

    def head_text_x(self) -> float:
        """Left edge of the section name — after the bullet and its gap."""
        return theme.RAIL_BULLET[0] + theme.SP_SM

    def head_alternate_x(self) -> float:
        """Left edge of the faded second name, SP_M after the section name."""
        return (self.head_text_x()
                + text_width(self._title, theme.T_SECTION) + theme.SP_M)

    def action_left_x(self) -> float:
        """Left edge of the head's left action, SP_M after the section name —
        or after the second name, when the head has one."""
        if self.head_alternate is not None:
            return (self.head_alternate_x() + self.head_alternate.width()
                    + theme.SP_M)
        return self.head_alternate_x()

    def action_right_x(self) -> float:
        """Left edge of the head's right action — measured back from the row's
        OWN right edge, so its right edge and the ``next`` chevron's are the
        same number at every window width."""
        if self.action_right is None:
            return self.width()
        return self.width() - self.action_right.width()

    def set_row_width(self, width: int) -> None:
        """Widen or narrow the row — the page's one seam into §8.5's geometry.

        Explicit rather than left to Qt's own resize, because a hidden widget
        banks its resize event instead of delivering it (``WA_PendingResizeEvent``)
        and a rail is built hidden.  ``_relayout`` is idempotent, so calling it
        here and again from ``resizeEvent`` costs a repaint and nothing else.
        """
        width = int(width)
        if width <= 0:
            return
        if width != self.width():
            self.resize(width, self.height())
        self._relayout()

    def _resize_strip(self):
        """The strip is the tiles' bounding box — ``(n-1)`` pitches plus a tile.

        **Not ``n * pitch - SP_ML``**, which is what stood here and is only the
        same number while the gap is exactly ``SP_ML``.  Above the reference
        width the gap grows, and that form would have left the strip up to
        23 px too wide — inflating ``max_offset`` by the same amount and
        letting the last page scroll into empty track.
        """
        n = len(self.tiles)
        self._strip.setFixedSize(
            max(0, (n - 1) * self._pitch + theme.TILE_W) if n else 0,
            theme.RAIL_TRACK_H)

    def _repitch(self, pitch: int):
        """Re-space the tiles, and carry the scroll position across with them.

        **The offset is re-snapped to the new pitch, not merely re-clamped.**
        It is always an exact multiple of the pitch, which is what makes
        exactly ONE tile clipped — the last one — and the clip is the rail's
        only cue that it scrolls.  Resize a scrolled rail without re-snapping
        and there is a part tile at the left as well, and the cue stops being
        distinguishable from a rendering accident.
        """
        old, self._pitch = self._pitch, pitch
        for i, t in enumerate(self.tiles):
            t.move(i * pitch, 0)
        self._resize_strip()
        if old and old != pitch:
            self._offset = int(round(self._offset / old) * pitch)

    def _relayout(self):
        top = self.head_y()
        width = self.width()
        track_w, count, pitch, _peek = theme.rail_metrics(width)
        self.highlight.set_band_width(width)
        self.highlight.setVisible(self.is_open())

        # Each action is exactly RAIL_HEAD_H tall at T_BUTTON, so it fills the
        # head band rather than being centred in it.
        if self.head_alternate is not None:
            self.head_alternate.move(round(self.head_alternate_x()), top)
        if self.action_left is not None:
            self.action_left.move(round(self.action_left_x()), top)
        if self.action_right is not None:
            self.action_right.move(round(self.action_right_x()), top)

        # The viewport is grown BEFORE the tiles are re-spaced and the offset
        # re-clamped: shrinking the clip after moving what it clips shows one
        # frame of tiles drawn outside it on a live drag-resize.
        track_y = top + theme.RAIL_HEAD_H + theme.RAIL_HEAD_GAP
        self._track_w, self._count = track_w, count
        self._viewport.setFixedSize(track_w, theme.RAIL_TRACK_H)
        self._viewport.move(0, track_y)
        self._repitch(pitch)

        # End controls: RAIL_END_GAP after the track, SP_SM apart, centred on
        # the track's own middle rather than the row's, so opening the band
        # cannot drift them.
        cy = track_y + theme.RAIL_TRACK_H / 2 - theme.SHAPE_ICON / 2
        x = track_w + theme.RAIL_END_GAP
        self.prev.move(round(x), round(cy))
        self.next.move(round(x + theme.SHAPE_ICON + theme.SP_SM), round(cy))
        self._apply_offset()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    # -------------------------------------------------------------- paging
    def max_offset(self) -> int:
        return max(0, self._strip.width() - self._track_w)

    def offset(self) -> int:
        return self._offset

    def page(self, direction: int):
        """Move by ``RAIL_PAGE`` tiles.

        **Two columns kept, not five tiles moved.**  A full-viewport turn
        leaves nothing on screen that was there before it, so the row loses its
        place; keeping two columns is what makes the jump readable, and that —
        not the number 5 — is the rule.  At the reference width ``count`` is 7
        and this is ``RAIL_PAGE``; a wider window turns more tiles and still
        keeps two.
        """
        step = max(1, self._count - 2) * self._pitch
        self.set_offset(self._offset + direction * step)

    def set_offset(self, value: int):
        value = max(0, min(int(value), self.max_offset()))
        if value != self._offset:
            self._offset = value
            self._apply_offset()

    def _apply_offset(self):
        """Clamp what ``_offset`` holds and put the strip where it says.

        Unconditional, and that is why ``_relayout`` calls this and not
        ``set_offset``: after a resize the offset may be unchanged while
        ``max_offset`` is not, and ``set_offset``'s no-change early return
        would leave the strip translated past the end of its own track with
        ``next`` disabled over blank space.
        """
        self._offset = max(0, min(int(self._offset), self.max_offset()))
        self._strip.move(-self._offset, 0)
        self._update_ends()

    def _update_ends(self):
        self.prev.setEnabled(self._offset > 0)
        self.next.setEnabled(self._offset < self.max_offset())

    # ----------------------------------------------------------- highlight
    def is_open(self) -> bool:
        return self._open_index >= 0

    def open_index(self) -> int:
        return self._open_index

    def _on_tile(self, index: int):
        # Same tile again closes; a different tile in the same row keeps the
        # band open and moves the marking.  No page is consulted — §9.7's rule
        # is that the row owns this outright.
        self.set_open(-1 if index == self._open_index else index)
        self.tile_clicked.emit(index)

    def _fill_highlight(self, index: int):
        """Hand the band the clicked tile's item, described.

        The description is fetched **on open and not on build**: five rails of
        twenty tiles is a hundred titles, and the band shows one.  A page with
        no library, or a title the library does not hold, yields ``None`` — the
        band's ordinary degraded state, not an error.
        """
        if not (0 <= index < len(self.tiles)):
            return
        item = self.tiles[index].item
        detail = None
        if self._detail_for is not None:
            detail = self._detail_for(getattr(item, "media_id", ""))
        self.highlight.set_content(item, detail)

    def set_open(self, index: int):
        if index == self._open_index:
            return
        was = self.is_open()
        self._open_index = index
        for t in self.tiles:
            t.set_selected(t.index == index)
        if index >= 0:
            self._fill_highlight(index)
        else:
            # Closing is the one transition ``set_content`` cannot see, and a
            # strip run outliving the band it was for is up to five ffmpeg
            # processes nobody is waiting for.
            self.highlight.stop_stills()
            self.highlight.close_flyouts()
        if self.is_open() != was:
            self._apply_height()
            self._relayout()
            self.geometry_changed.emit()
        if self.is_open():
            self.highlight_opened.emit()

    def close_highlight(self):
        self.set_open(-1)

    # ------------------------------------------------------------- painting
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        y = self.head_y()
        cy = y + theme.RAIL_HEAD_H / 2.0
        bw, bh = theme.RAIL_BULLET

        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.ACCENT_BASE))
        p.drawPolygon(triangle(bw / 2.0, cy, bw, bh, "right"))

        x = self.head_text_x()
        w = text_width(self._title, theme.T_SECTION)
        draw_text(p, QRectF(x, y, w + 2, theme.RAIL_HEAD_H), self._title,
                  theme.T_SECTION, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter)

        # The rule is what is LEFT OVER, and both of its ends are conditional:
        # it starts after the left action if there is one and after the name if
        # there is not, and it stops before the right action if there is one
        # and on the content edge if there is not.  Four cases, which is three
        # more than this had, and is the price of the arrangement.
        rule_a = x + w + theme.SP_SM
        if self.head_alternate is not None:
            rule_a = (self.head_alternate.x() + self.head_alternate.width()
                      + theme.SP_M)
        if self.action_left is not None:
            rule_a = (self.action_left.x() + self.action_left.width()
                      + theme.SP_M)
        rule_b = self.width()
        if self.action_right is not None:
            rule_b = self.action_right.x() - theme.SP_M
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
        if rule_b > rule_a:
            p.drawLine(QPointF(rule_a, cy), QPointF(rule_b, cy))
        p.end()


# The placeholder table that used to live here is **deleted, not edited** —
# ``app/library.py`` landed and §9 said what to do with it.  A row with no items
# draws its head, its rule and an empty track: an empty rail is a rail waiting
# for an entry, and it says so by looking like one rather than by carrying a
# sentence the design never asked for.
