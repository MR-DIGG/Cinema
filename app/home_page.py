"""The home page — ``ROUGH_UI_DEVELOPMENT.md`` §1–§8, ``LAYOUT.md`` §8.

The one screen that answers *what was I watching*, *what should I watch* and
*what else is there* without a menu, a search field or a second click.  Three
bands inside the content box, in the order §7 fixes them:

    header    BAND_HEADER  settings · Top 4
    resume    BAND_RESUME  hero diamond + text column
    rails     BAND_RAILS   Recently Watched, Watchlist

The two page tabs, Explore and Log, are the exception: they hang from y 0 and
cross into the header band from above rather than sitting inside it.  They are
the only shapes in the app that reach past the SP_PAGE margin, and they do it
on purpose (``theme`` §8.2).

The two rails and the Top 4 read the live ``UserProfile`` and are described by
``Library``; only the resume hero still runs on a placeholder table at the
bottom of this module, and it is **deleted, not edited** when playback lands —
the same rule Explore followed, and the reason the placeholder is named so
obviously.  Most controls still emit a signal that is listened to by nothing.

Positioning follows Explore's convention: absolute moves at the 1440 × 900
reference rather than nested layouts, because the design is exact at that size
and the window minimum is now the same frame (``theme`` §9).  Two things track
the window rather than the reference — the rails band runs to the bottom edge,
and the Top 4 block is right-aligned — and both are computed in one place,
``_apply_layout``.

**Why the resume block disappears when a highlight opens.**  A tile click opens
``TileRow``'s 220 px band above its row (``LAYOUT.md`` §9.7), and Home inherits
that from the shared row rather than special-casing it.  Band, gap and row come
to 376 px; the rails band is 292, and even spending the bottom page margin only
reaches 332.  No arrangement of §7's bands fits it, so while a band is open the
rails take the whole page below the header and the resume block is not drawn.

That is enough on its own: two rows and a band measure 542 against the 576 the
page has below the header, so **both rows stay**.  Hiding the row that was not
clicked was the other way to find the space, and it costs more than it saves —
the rail the user was not looking at vanishing is a bigger change to the page
than the hero doing so, and the hero is the one thing on the screen a highlight
is actually competing with.  The header never moves either way: a tile click
may not cost the page its own navigation.
"""

from PySide6.QtCore import Qt, QPointF, QRectF, Signal
from PySide6.QtGui import (QBrush, QColor, QPainter, QPainterPath, QPen,
                           QPolygonF)
from PySide6.QtWidgets import QWidget

from . import stills, theme, user_tags
from .library import Rail, RailSpec
from .user_tags import TagView
from .tiles import SEE_ALL_ACTION, TileRow, TitleBand
from .wash import paint_wash
from .widgets import (FacetButton, HexButton, SettingsButton, diamond,
                      draw_glyph, draw_text, hexagon_v, paint_progress,
                      text_width, triangle)

# The two rails this page owns.  Specs rather than bare strings so they go
# through the same ``TileRow.from_rail`` path a genre rail does — the head text
# is written once, here, and §8's promise that Recently Watched and a genre rail
# are the same object stays true at the call site as well as in the class.
#: Which rail, spelled the profile's own way.  ``see_all_requested`` carries
#: one of these and ``_refs`` looks up a method by it, so the string that
#: crosses to ``MainWindow`` and the string that reaches ``UserProfile`` are
#: the same string and nothing has to translate between them (§16).
RECENTLY_WATCHED_KEY = "recently_watched"
WATCHLIST_KEY = "watchlist"

#: The hero's still is cut at the resume position rounded to this grid, not at
#: the exact second — a position moves on every pause, the stills cache
#: deletes nothing by design (``stills`` module docstring), and exact-second
#: keys would grow ``stills\{file_id}\`` without bound to store frames nobody
#: can tell apart.  Ten seconds keeps repeated pauses on a handful of files.
#: Settled with the user 2026-08-24.
HERO_STILL_QUANT_S = 10.0

RECENTLY_WATCHED_RAIL = RailSpec(RECENTLY_WATCHED_KEY, "Recently watched",
                                 RECENTLY_WATCHED_KEY)
#: The first rail's OTHER list (Ian, 2026-10-27): Recently Watched cut down to
#: what is genuinely part-way through.  Its kind is ``recently_watched``
#: because that is where its titles come from — it is a filter on that list,
#: not a list of its own, so the profile gains no field for it.
CONTINUE_WATCHING_KEY = "continue_watching"
CONTINUE_WATCHING_RAIL = RailSpec(CONTINUE_WATCHING_KEY, "Continue watching",
                                  RECENTLY_WATCHED_KEY)
#: A film whose resume point is at or past this share of its runtime is
#: treated as watched, not as one to continue — the closing stretch and the
#: credits, where a stop is a stop and not a pause.  Ian's figure.
CONTINUE_WATCHING_FILM_CEILING = 0.90
WATCHLIST_RAIL = RailSpec(WATCHLIST_KEY, "Watchlist", WATCHLIST_KEY)


# ================================================================ the two tabs

class PageTab(FacetButton):
    """A way off this page: the §4 hexagon stood on end, hanging from the top.

    Not a ``HexButton`` with an orientation flag.  That class centres a glyph
    and a label on one horizontal axis, takes its height from ``SHAPE_NAV``,
    and draws a shape that fits inside its own widget — a tab shares none of
    the three, and threading an orientation through all of it would leave two
    layouts in one paint method for the sake of one shared polygon call.  What
    is genuinely shared is the polygon, and that is ``hexagon_v``.

    **The shape starts above the widget.**  ``shape_rect`` returns a box whose
    top is ``HEX_NOTCH`` px negative, so the upper point is drawn off the page
    and Qt clips it: the tab reads as descending from beyond the screen rather
    than as an object placed near the top.  Two consequences look like bugs and
    are not.  The cut end carries no border, because there is no edge up there
    to stroke.  And a press insets three sides and holds the top, so it shows
    only as the flat top narrowing by two ``PRESSED_INSET``\ s — the same press
    as every other control, less of it, because a quarter of the shape it would
    have moved is off the page.

    The label is **rotated 90° clockwise, reading downward**, which is what
    "sideways" means for a control the eye meets travelling down the page.  Its
    length is measured rather than fixed, unlike the tab's: there is no drawn
    edge for a fixed length to hold steady against, and it is centred inside a
    tab the theme already rounded up past the widest plausible label.

    Neither tab carries a glyph — ``theme`` §8.2 has that argument.
    """

    def __init__(self, label: str, length: int, parent=None,
                 accent: bool = False):
        super().__init__(parent)
        self._label = label
        self._accent = accent
        self.setFixedSize(theme.TAB_W, length)
        self.setToolTip(label)
        self.setAccessibleName(label)

    def shape_rect(self, inset: float = 0.0) -> QRectF:
        """The polygon's box — ``HEX_NOTCH`` taller than the widget, upward.

        ``inset`` pulls the left, right and bottom edges in and **leaves the
        top where it is**, which is why ``hexagon_v`` has no ``inset`` argument
        of its own: a symmetric one would be wrong at every call site there is.
        It matters most for the focus ring — at an inset of five the
        shape's upper shoulders land five px *inside* the widget, and its two
        slanted top edges reappear as a dog-ear in each corner — a ring that
        is visibly a hexagon on a tab whose whole point is that its top is
        cut off.  Holding the top at ``-HEX_NOTCH`` puts the shoulders back on
        y 0, so the ring is cut exactly where the body is.
        """
        return QRectF(inset, -theme.HEX_NOTCH, self.width() - 2 * inset,
                      self.height() + theme.HEX_NOTCH - inset)

    def hitButton(self, pos):
        return hexagon_v(self.shape_rect()).containsPoint(QPointF(pos),
                                                          Qt.OddEvenFill)

    def paint_body(self, p: QPainter):
        inset = self.body_inset()
        if self._accent:
            # A filled control has no fill left to lighten, so hover moves the
            # edge instead.  ``HexButton``'s accent rule, restated because this
            # class does not inherit from it.
            edge = QColor(theme.TEXT_ON_ACCENT if self.hot
                          else theme.ACCENT_BASE)
            fill = QColor(theme.ACCENT_BASE)
            label_colour = theme.TEXT_ON_ACCENT
            ring = theme.TEXT_ON_ACCENT
        else:
            edge = (QColor(theme.ACCENT_BASE) if self.hot
                    else QColor(*theme.LINE_CONTROL_RGBA))
            fill = QColor(theme.SURFACE_CONTROL_HOVER if self.hot
                          else theme.SURFACE_CONTROL)
            label_colour = (theme.TEXT_PRIMARY if self.hot
                            else theme.TEXT_SECONDARY)
            ring = theme.ACCENT_BASE

        p.setPen(QPen(edge, theme.BORDER_W))
        p.setBrush(QBrush(fill))
        p.drawPolygon(hexagon_v(self.shape_rect(inset), theme.HEX_NOTCH))

        if self.hasFocus():
            p.setPen(QPen(QColor(ring), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(hexagon_v(
                self.shape_rect(inset + theme.BORDER_W + 3), theme.HEX_NOTCH))

        lw = text_width(self._label, theme.T_BUTTON)
        p.save()
        p.translate(self.width() / 2.0, (self.height() - lw) / 2.0)
        p.rotate(90)
        draw_text(p, QRectF(0, -self.width() / 2.0, lw + 2, self.width()),
                  self._label, theme.T_BUTTON, label_colour,
                  Qt.AlignLeft | Qt.AlignVCenter)
        p.restore()


class ExploreButton(PageTab):
    """The way to the Explore page.  Accent-filled, and the longer of the two.

    Two lines of configuration and the identity the name register reserves for
    it (§16.3).  It is **the only solid accent object in the header**, which is
    what makes it read as the primary way out rather than one control among
    twenty — and it is why ``LogButton`` beside it takes a control surface
    instead of becoming a second accent.

    It is not the only one on the *page*: ``ResumeBlock``'s Resume pill is
    accent too, one band down, and so are Close on the confirm panel, Add on
    the screenshot window and whichever stage Manage Data is offering next.
    The rule that actually holds is **one accent per band** — the thing to do
    here, wherever the eye currently is.  Explore is the header's and Resume is
    the resume block's; they never share a band, so neither has to compete for
    the word "primary".
    """

    def __init__(self, parent=None):
        super().__init__("Explore", theme.EXPLORE_TAB_L, parent, accent=True)


class LogButton(PageTab):
    """The way to the log page, which does not exist yet (``LAYOUT.md`` §7).

    Its ``clicked`` reaches ``HomePage.log_requested`` and stops there, as
    ``top4_clicked`` and ``see_all_requested`` already do.  It is drawn anyway
    rather than held back until it leads somewhere: the pair is the
    composition, and adding the second half later would move the first.
    """

    def __init__(self, parent=None):
        super().__init__("Log", theme.LOG_TAB_L, parent)


# =============================================================== top 4 block

class Top4Display(QWidget):
    """Four interlocked triangles and a numbered legend — §8.3.

    The one region the shape rule turns into a picture rather than a control.
    Four triangles of ``TOP4_TRI_BASE`` × ``TOP4_TRI_H``, each offset half a
    base from the last and alternating direction, so together they occupy
    ``TOP4_GROUP_W`` × ``TOP4_TRI_H`` and read as one zigzag range rather than
    four objects.

    **Z descends with rank and never moves** — rank 1 in front, 4 behind, which
    is deliberately the opposite of Explore's source toggle, where the front
    diamond is whichever is *selected*: there the layering is state, here it is
    a picture of a ranking and layering it any other way would draw the wrong
    data.  Worth knowing what that z-order actually buys, though: at exactly
    half a base the triangles **tessellate**, sharing edges rather than
    overlapping in area, so the order decides only which of two hairlines wins
    along a shared edge.  It is still not free to reverse — the seams would
    then read as belonging to the lower-ranked triangle — but no wash is ever
    hidden by another.

    The titles fit neither inside the triangles nor under them — the interlock
    leaves no room — so they are a numbered legend to the left, and reading
    order is legend-then-picture, which is the right way round for something
    chart-shaped.

    One thing the design does not specify and this decides: each triangle
    carries a hairline edge.  Without it two adjacent washes whose hues happen
    to be close merge into one shape and the weave disappears.

    **The label opens the picker, and since 2026-08-25 the slots open §9.10's
    band** (§8.3).  A slot is its triangle *and* its legend row — one region
    per rank, because the words have always lit when the triangle was hovered,
    so the two halves were already one object to look at.  Ian asked for the
    words; wiring the triangle to anything else would have been two answers to
    one press.

    The label is a hit REGION and not a child ``TextAction``, for two reasons:
    this widget already hit-tests four polygons and tracks hover across them,
    so a fifth region is the mechanism it has rather than a new one; and a
    child would pull the label out of ``paintEvent`` and split one drawing
    across two objects for one word.

    **Nothing is drawn at rest.**  §8 gives the header band exactly one accent
    — the Explore tab's — and a permanent underline under this label would be a
    second.  Hover turns the label ``TEXT_PRIMARY`` and the cursor to a hand,
    which is the whole affordance, and it is the same *hover reveals* idiom the
    triangles below it and the picker's slot hexagons already use.

    That also fixes something that was wrong before there was anything to
    click: the widget used to set ``PointingHandCursor`` over all 606 × 194 of
    itself, including the legend column and the empty space above it, so the
    pointer promised an action everywhere and delivered one nowhere.  The
    cursor is now per-region.
    """

    rank_clicked = Signal(int)          # 1–4; nothing listens yet
    #: The label was pressed — Settings, on the Top 4 picker (§8.3).
    top4_settings_requested = Signal()

    def __init__(self, entries=(), parent=None):
        super().__init__(parent)
        # Four entries always, rank 1 first: ``(title, wash_index, still)`` for
        # a held slot and ``None`` for an empty one.  Positional, like the
        # picker's slots — an empty rank 2 is still rank 2, so rank 3's
        # triangle does not move when 2 is cleared (§11.2).
        self.entries = [None] * 4
        self._hover_rank = 0
        self._label_hot = False
        self.setMouseTracking(True)
        self.setFixedSize(theme.TOP4_BLOCK_W,
                          theme.TOP4_LABEL_H + theme.SP_SM + theme.TOP4_TRI_H)
        self.set_entries(entries)

    #: What the label prints.  Named because three places need it to agree —
    #: the painter, the width measurement and the hit region — and a literal in
    #: each is how one of them ends up measuring a string it does not draw.
    LABEL = "Top 4"

    def set_entries(self, entries):
        """Replace all four.  Short lists are padded, long ones cut.

        An entry is ``(title, wash_index)`` or ``(title, wash_index, still)``,
        where ``still`` is a ``stills.StillView`` or ``None``.  The two-part
        form is still accepted: every caller that has nothing to say about a
        picture should not have to say ``None`` about one.
        """
        got = [self._as_entry(e) for e in list(entries)[:4]]
        self.entries = got + [None] * (4 - len(got))
        self.update()

    @staticmethod
    def _as_entry(raw):
        if raw is None:
            return None
        parts = tuple(raw)
        if len(parts) >= 3:
            return (parts[0], parts[1], parts[2])
        return (parts[0], parts[1], None)

    # -------------------------------------------------------------- geometry
    def group_x(self) -> float:
        """Left edge of the triangles — the block is legend, gap, picture."""
        return theme.TOP4_LEGEND_W + theme.SP_2XL

    def group_y(self) -> float:
        return theme.TOP4_LABEL_H + theme.SP_SM

    def label_rect(self) -> QRectF:
        """The pressable region under ``TOP 4`` — the ONE source for painting
        the hover state and for hit-testing it.

        As wide as the painted text plus ``SP_S`` either side, right-aligned
        where the label is drawn, and running the full ``TOP4_LABEL_H`` plus
        the ``SP_SM`` gap below it — 24 px, and it may take that gap because
        nothing else is in it and the rank-1 triangle's box begins exactly
        where it ends.

        **24 is under ``HIT_MIN`` 44, deliberately.**  ``TextAction`` — the
        app's other control with no container — is 18 px tall at ``T_BUTTON``
        and has been in two rail heads since August, so a text action smaller
        than the floor is the established exception rather than a new one.  The
        floor exists for shapes with an edge to grow; growing this one downward
        would take 20 px off rank 1's triangle, and upward is outside the
        widget.
        """
        w = text_width(self.LABEL, theme.T_MICRO) + 2 * theme.SP_S
        w = min(w, float(self.width()))
        return QRectF(self.width() - w, 0.0, w,
                      float(theme.TOP4_LABEL_H + theme.SP_SM))

    def triangle_at(self, i: int) -> QPolygonF:
        """Rank ``i`` (0-based) as a polygon in this widget's coordinates."""
        cx = self.group_x() + theme.TOP4_TRI_STEP * (i + 1)
        cy = self.group_y() + theme.TOP4_TRI_H / 2.0
        return triangle(cx, cy, theme.TOP4_TRI_BASE, theme.TOP4_TRI_H,
                        "down" if i % 2 == 0 else "up")

    def legend_rect(self, i: int) -> QRectF:
        """Rank ``i`` (0-based) as a box round its legend row.

        **The one source for the row's y, shared with ``_paint_legend``.**  The
        stack is centred against the triangles rather than hung from the top,
        so the arithmetic is not something a hit region can approximate — it
        has to be the same arithmetic or the words light one row above where
        the cursor is.

        The box runs the full legend column and ``TOP4_ROW_GAP`` taller than
        the text, taking half the gap either side: rows are 20 px at
        ``T_TILE_TITLE`` and four of them at `HIT_MIN` would be 176 px against
        a 194 px block, which leaves no room for the block itself.  This is
        `label_rect`'s exception one more time, and for the same reason — a
        text region with no shape has nowhere to grow.
        """
        row_h = theme.T_TILE_TITLE.px + 4
        n = len(self.entries)
        total = n * row_h + (n - 1) * theme.TOP4_ROW_GAP
        top = self.group_y() + (theme.TOP4_TRI_H - total) / 2.0
        y = top + i * (row_h + theme.TOP4_ROW_GAP)
        pad = theme.TOP4_ROW_GAP / 2.0
        return QRectF(0.0, y - pad, float(theme.TOP4_LEGEND_W), row_h + 2 * pad)

    def rank_at(self, pos) -> int:
        """Which rank is under ``pos``, honouring the fixed z-order.  0 = none.

        **The words count as well as the triangle, since 2026-08-25.**  The
        legend already lit when its triangle was hovered, so the two halves
        have always been one object to look at; this makes them one object to
        press.  An empty slot answers 0 from the legend even though its box
        exists — there is no title under it, and a hand cursor over a slot that
        cannot be opened is the promise `label_rect`'s docstring complains
        about.
        """
        pt = QPointF(pos)
        for i in range(len(self.entries)):          # rank 1 first: it is on top
            if self.triangle_at(i).containsPoint(pt, Qt.OddEvenFill):
                return i + 1
        for i, entry in enumerate(self.entries):
            if entry is not None and self.legend_rect(i).contains(pt):
                return i + 1
        return 0

    # ----------------------------------------------------------------- mouse
    def mouseMoveEvent(self, event):
        pos = event.position()
        label = self.label_rect().contains(pos)
        # The label wins where the two could overlap, which they cannot today —
        # stated anyway, because a region that silently loses to another is how
        # a control becomes unpressable without anything looking wrong.
        rank = 0 if label else self.rank_at(pos)
        if (rank, label) != (self._hover_rank, self._label_hot):
            self._hover_rank = rank
            self._label_hot = label
            # Per-region, not per-widget.  Both the label and a filled rank
            # lead somewhere now — the label to the picker, a rank to §9.10's
            # band — so both promise it and the empty space still does not.
            self.setCursor(Qt.PointingHandCursor if (label or rank)
                           else Qt.ArrowCursor)
            self.update()

    def leaveEvent(self, event):
        self._hover_rank = 0
        self._label_hot = False
        self.setCursor(Qt.ArrowCursor)
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position()
        event.accept()
        if self.label_rect().contains(pos):
            self.top4_settings_requested.emit()
            return
        rank = self.rank_at(pos)
        if rank:
            self.rank_clicked.emit(rank)

    # --------------------------------------------------------------- drawing
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        draw_text(p, QRectF(0, 0, self.width(), theme.TOP4_LABEL_H),
                  self.LABEL, theme.T_MICRO,
                  theme.TEXT_PRIMARY if self._label_hot else theme.TEXT_SECONDARY,
                  Qt.AlignRight | Qt.AlignVCenter)

        # Back to front, so rank 1 finishes on top.
        for i in reversed(range(len(self.entries))):
            self._paint_triangle(p, i)
        self._paint_legend(p)
        p.end()

    def _paint_triangle(self, p: QPainter, i: int):
        poly = self.triangle_at(i)
        down = (i % 2 == 0)
        entry = self.entries[i]
        hot = self._hover_rank == i + 1

        if entry is None:
            # An empty slot is the picker's empty slot: a control surface and
            # a hairline, no wash, no numeral.  The legend line beside it is
            # blank too, so a fresh account's Top 4 is four empty shapes and
            # nothing pretending to be a title.
            p.setPen(QPen(QColor(theme.ACCENT_BASE) if hot
                          else QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
            p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
            p.drawPolygon(poly)
            return

        _title, wash_index, still = entry

        # The still if there is one, the wash if there is not.  ``paint_still``
        # answers False for a missing or unreadable file as well as for a slot
        # that never had one, so a deleted cache folder degrades to the picture
        # the slot had before — which is the whole reason the cache is allowed
        # to be deleted (§9.7).
        if not stills.paint_still(p, poly.boundingRect(), poly, still):
            p.save()
            clip = QPainterPath()
            clip.addPolygon(poly)
            p.setClipPath(clip)
            paint_wash(p, poly.boundingRect(), wash_index)
            p.restore()

        p.setPen(QPen(QColor(theme.ACCENT_BASE) if hot
                      else QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(poly)

        # The numeral sits at the wide end, which is the top of a down-pointing
        # triangle and the bottom of an up-pointing one — the only part of
        # either that is wide enough to hold it.
        box = poly.boundingRect()
        inset = theme.TOP4_NUM_INSET[0 if down else 1]
        h = theme.T_NUMERAL.px + 4
        y = box.top() + inset if down else box.bottom() - inset - h
        draw_text(p, QRectF(box.left(), y, box.width(), h), str(i + 1),
                  theme.T_NUMERAL, theme.TEXT_ON_ACCENT,
                  Qt.AlignHCenter | Qt.AlignVCenter)

    def _paint_legend(self, p: QPainter):
        # **Drawn inside ``legend_rect``, not beside it.**  The row's y was
        # computed here and hit-tested there until the words became pressable,
        # and two copies of a centring calculation is how a hit region ends up
        # one row off what it lights.
        row_h = theme.T_TILE_TITLE.px + 4
        num_w = text_width("4", theme.T_LEGEND) + theme.SP_S
        for i, entry in enumerate(self.entries):
            if entry is None:
                continue
            box = self.legend_rect(i)
            y = box.top() + (box.height() - row_h) / 2.0
            title = entry[0]
            hot = self._hover_rank == i + 1
            draw_text(p, QRectF(0, y, num_w, row_h), str(i + 1),
                      theme.T_LEGEND, theme.ACCENT_BASE,
                      Qt.AlignLeft | Qt.AlignVCenter)
            draw_text(p, QRectF(num_w, y, theme.TOP4_LEGEND_W - num_w, row_h),
                      title, theme.T_TILE_TITLE,
                      theme.ACCENT_BASE if hot else theme.TEXT_PRIMARY,
                      Qt.AlignLeft | Qt.AlignVCenter, elide=True)


# ================================================================ resume band

class ResumeHero(FacetButton):
    """The 272 px hero: a wash clipped to a diamond, with a play diamond in it.

    The largest object on the screen by a wide margin, and still only two
    thirds of the band's width — which is what stops the page feeling crowded.
    An earlier draft ran it at 512 × 288 and the whole composition tipped over.

    Hit-tested by polygon, so the corners of its bounding box belong to the
    page behind it rather than to a 272 px square of dead space.
    """

    def __init__(self, wash_index: int, parent=None):
        super().__init__(parent)
        self.wash_index = wash_index
        #: A ``stills.StillView`` of the frame at the resume point, or
        #: ``None`` — §18.9's picture behind the hero.  The wash stays the
        #: fallback for every ordinary absence: frame not cut yet, no ffmpeg,
        #: no probed copy — the same posture ``view_for_ref`` gives the Top 4.
        self.still_view = None
        self.setFixedSize(theme.HERO_SIZE, theme.HERO_SIZE)
        self.setToolTip("Resume")
        self.setAccessibleName("Resume watching")

    def set_wash_index(self, wash_index: int):
        if self.wash_index != wash_index:
            self.wash_index = wash_index
            self.update()

    def set_still_view(self, view):
        """The cut frame, or ``None`` to fall back to the wash."""
        if self.still_view is not view:
            self.still_view = view
            self.update()

    def hitButton(self, pos):
        return diamond(QRectF(self.rect())).containsPoint(QPointF(pos),
                                                          Qt.OddEvenFill)

    def paint_body(self, p: QPainter):
        box = QRectF(self.rect())
        inset = self.body_inset()
        shape = diamond(box, inset)

        # The still, when there is one — ``paint_still`` clips to the diamond
        # and paints its own black behind a frame narrower than the shape.
        # False means "no picture after all" (file gone, undecodable), and the
        # wash answers exactly as it did before stills existed.
        if not (self.still_view is not None
                and stills.paint_still(p, box, shape, self.still_view)):
            p.save()
            clip = QPainterPath()
            clip.addPolygon(shape)
            p.setClipPath(clip)
            paint_wash(p, box, self.wash_index)
            p.restore()

        p.setPen(QPen(QColor(theme.ACCENT_BASE) if self.hot
                      else QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(shape)

        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.drawPolygon(diamond(box, inset + theme.BORDER_W + 6))

        play = QRectF(0, 0, theme.HERO_PLAY, theme.HERO_PLAY)
        play.moveCenter(box.center())
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.ACCENT_BASE))
        p.drawPolygon(diamond(play))
        draw_glyph(p, "play", play.center().x(), play.center().y(),
                   theme.HERO_PLAY_GLYPH, QColor(theme.TEXT_ON_ACCENT))


class AddDiamondButton(FacetButton):
    """The ``SHAPE_ACTION`` diamond at the end of the resume row — "add".

    Sibling to ``IconDiamondButton`` and deliberately not the same class: that
    one is a rail end control at ``SHAPE_ICON`` 44 with a stroked chevron and a
    disabled state that means "the rail is at its end".  This one is
    ``SHAPE_ACTION`` 48, is never disabled, and carries a plus.  Sharing them
    would mean a size argument and a glyph argument on a class whose whole job
    is to be the chevron.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(theme.SHAPE_ACTION, theme.SHAPE_ACTION)
        self.setToolTip("Add to watchlist")
        self.setAccessibleName("Add to watchlist")

    def hitButton(self, pos):
        return diamond(QRectF(self.rect())).containsPoint(QPointF(pos),
                                                          Qt.OddEvenFill)

    def paint_body(self, p: QPainter):
        box = QRectF(self.rect())
        inset = self.body_inset()
        p.setPen(self.surface_pen())
        p.setBrush(self.surface_brush())
        p.drawPolygon(diamond(box, inset))

        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(diamond(box, inset + theme.BORDER_W + 3))

        draw_glyph(p, "plus", box.center().x(), box.center().y(), 16,
                   self.ink())


class ResumeBlock(QWidget):
    """Hero, text column and the three actions — §8.4.

    One widget rather than five siblings on the page, because the whole block
    appears and disappears together when a highlight opens, and because the
    text column's vertical position is measured against the hero rather than
    against the band.

    The stack inside the column is ``RESUME_STACK``: label → title → episode →
    progress → actions.  Its total height is measured here and the column is
    centred on the hero, so a font whose ascent differs cannot leave the two
    out of register.
    """

    resume_requested = Signal()
    start_over_requested = Signal()
    #: Carries the media_id, because the window that writes the watchlist has
    #: no other way to know which title the hero is showing.  A payload-less
    #: version of this signal is what left the ``+`` unwireable.
    add_requested = Signal(str)

    def __init__(self, title: str, episode: str, fraction: float,
                 remaining: str, wash_index: int, parent=None):
        super().__init__(parent)
        self._title = title
        self._episode = episode
        self._fraction = fraction
        self._remaining = remaining
        #: Empty while the hero is the placeholder — there is no title behind
        #: it to add, and the ``+`` says so by doing nothing rather than by
        #: being disabled: it is never disabled (see ``AddDiamondButton``), and
        #: a fourth state invented for a placeholder outlives the placeholder.
        self._media_id = ""

        self.hero = ResumeHero(wash_index, self)
        self.hero.move(0, 0)
        self.hero.clicked.connect(self.resume_requested)

        # Both pills are HexButtons at SHAPE_ACTION height — the same class the
        # header hexagons use, per §6.  Only the fill differs: Resume is the
        # primary and takes the accent, Start over is the secondary and takes a
        # control surface.
        self.resume_button = HexButton("Resume", "play", theme.RESUME_PILL_W,
                                       theme.SHAPE_ACTION, self, accent=True)
        self.start_over_button = HexButton("Start over", "rewind",
                                           theme.STARTOVER_PILL_W,
                                           theme.SHAPE_ACTION, self)
        self.add_button = AddDiamondButton(self)
        self.resume_button.clicked.connect(self.resume_requested)
        self.start_over_button.clicked.connect(self.start_over_requested)
        self.add_button.clicked.connect(
            lambda: self.add_requested.emit(self._media_id))

        self.setFixedSize(
            theme.HERO_SIZE + theme.RESUME_TEXT_GAP + theme.RESUME_TEXT_W,
            theme.HERO_SIZE)
        self._place_actions()

    # ------------------------------------------------------------------ data
    def media_id(self) -> str:
        return self._media_id

    def set_content(self, media_id: str, title: str, episode: str,
                    fraction: float, remaining: str, wash_index: int):
        """Put a real title behind the hero — §9.12.

        **Set rather than rebuilt.**  The block is one widget holding a hero
        and three controls at measured positions, and destroying it on every
        profile write would churn four widgets to change four strings.  The
        geometry is unchanged by definition, which is also what keeps every
        assertion about the action row valid across a refresh.
        """
        self._media_id = media_id or ""
        self._title = title
        self._episode = episode
        self._fraction = fraction
        self._remaining = remaining
        self.hero.set_wash_index(wash_index)
        self.update()

    # -------------------------------------------------------------- geometry
    def text_x(self) -> float:
        return theme.HERO_SIZE + theme.RESUME_TEXT_GAP

    def stack_height(self) -> float:
        """The text column's own height, so it can be centred on the hero."""
        label_h = theme.T_MICRO.px + 4
        title_h = theme.T_DISPLAY.px * theme.T_DISPLAY.leading
        episode_h = theme.T_BODY.px * theme.T_BODY.leading
        a, b, c, d = theme.RESUME_STACK
        return (label_h + a + title_h + b + episode_h + c
                + theme.PROGRESS_ROW_H + d + theme.SHAPE_ACTION)

    def stack_top(self) -> float:
        return (theme.HERO_SIZE - self.stack_height()) / 2.0

    def actions_y(self) -> float:
        return self.stack_top() + self.stack_height() - theme.SHAPE_ACTION

    def _place_actions(self):
        x = self.text_x()
        y = round(self.actions_y())
        self.resume_button.move(round(x), y)
        x += theme.RESUME_PILL_W + theme.SP_M
        self.start_over_button.move(round(x), y)
        x += theme.STARTOVER_PILL_W + theme.SP_M
        self.add_button.move(round(x), y)

    # --------------------------------------------------------------- drawing
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        x = self.text_x()
        w = theme.RESUME_TEXT_W
        y = self.stack_top()
        a, b, c, _d = theme.RESUME_STACK

        h = theme.T_MICRO.px + 4
        draw_text(p, QRectF(x, y, w, h), "Resume watching", theme.T_MICRO,
                  theme.ACCENT_BASE, Qt.AlignLeft | Qt.AlignVCenter)
        y += h + a

        h = theme.T_DISPLAY.px * theme.T_DISPLAY.leading
        draw_text(p, QRectF(x, y, w, h), self._title, theme.T_DISPLAY,
                  theme.TEXT_PRIMARY, Qt.AlignLeft | Qt.AlignVCenter,
                  elide=True)
        y += h + b

        h = theme.T_BODY.px * theme.T_BODY.leading
        draw_text(p, QRectF(x, y, w, h), self._episode, theme.T_BODY,
                  theme.TEXT_SECONDARY, Qt.AlignLeft | Qt.AlignVCenter,
                  elide=True)
        y += h + c

        self._paint_progress(p, x, y)

    def _paint_progress(self, p: QPainter, x: float, y: float):
        """The playhead — ``widgets.paint_progress`` plus the time remaining.

        The hairline-and-triangle itself moved to ``widgets.py`` when Manage
        Data needed the same picture for a running data job; what stays here is
        the one thing that is this block's own, the trailing duration.
        """
        paint_progress(p, x, y, theme.PROGRESS_LEN, self._fraction)

        draw_text(p, QRectF(x + theme.PROGRESS_LEN + theme.SP_M,
                            y, theme.RESUME_TEXT_W, theme.PROGRESS_ROW_H),
                  self._remaining, theme.T_MICRO, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignVCenter)


# ================================================================= the rails

class RailsBand(QWidget):
    """Host for the two rails, and the thing that grows when one opens.

    A plain container and not a scrolling viewport.  Explore needs one because
    five rails never fit; here there are two, and while a highlight is open
    there is only one — so with the resume block out of the way everything
    always fits inside the page and a scrollbar would be a control with nothing
    to do.  Children still clip to it, which is the safety net if that ever
    stops being true.
    """

    layout_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        #: §9.10's band — one committed title, above both rails.  It lives
        #: HERE rather than on the page because everything that already keeps
        #: two rails from both being open, and everything that re-stacks them
        #: when one grows, is in this class.  ``clear()`` does not touch it: a
        #: rail is replaced wholesale on a profile change, and a title
        #: somebody asked to see is not.
        self.title_band = TitleBand(self)
        self.title_band.geometry_changed.connect(self.relayout)
        self.title_band.highlight_opened.connect(
            lambda: self._on_row_opened(self.title_band))

    def add_row(self, row: TileRow):
        # ``show()`` is not redundant with ``setParent``.  A ``TileRow`` is
        # built parentless and reparented here; Qt only auto-shows a child
        # whose new parent has not been created yet, so the FIRST pair — added
        # while the window is still being assembled — appears, and every rail
        # rebuilt after ``MainWindow.show()`` arrives hidden.  That is why this
        # only ever went wrong on the SECOND fill: ``refresh_rails`` runs on
        # ``profile_changed``, so watching anything or pressing the band's own
        # ``+`` blanked both rails, and the reopened highlight went with them —
        # while ``rails.open_row()`` still answered, which is why every check
        # stayed green.  ``ExplorePage._rebuild_rails`` has always called this;
        # the two pages now build a rail the same way.
        row.setParent(self)
        row.set_row_width(self.width())
        row.show()
        row.geometry_changed.connect(self._on_row_geometry)
        row.highlight_opened.connect(lambda r=row: self._on_row_opened(r))
        self.rows.append(row)
        self.relayout()

    def clear(self):
        """Drop every row.  What a profile change costs.

        The rows are **replaced, not refilled**, because a ``TileRow`` builds
        its tiles once in its constructor and a rail's contents change wholesale
        — a swap of account replaces both lists at once (§11.3).  An open
        highlight goes with them, which is right: the band was opened on a tile
        that may no longer be in the rail.
        """
        for row in self.rows:
            row.setParent(None)
            row.deleteLater()
        self.rows = []

    def open_row(self):
        for r in self.rows:
            if r.is_open():
                return r
        return None

    def any_open(self) -> bool:
        """A band of either kind is up — what the resume block gives way to.

        ``open_row`` answers *which rail* and is still what the callers that
        need a row use; this answers the question the page's layout actually
        asks, which the title band changed the answer to.
        """
        return self.open_row() is not None or self.title_band.is_open()

    def _on_row_opened(self, opened: TileRow):
        # One band at a time, and the rule lives here rather than in TileRow:
        # §9.7 gives the row the click outright, so no row may know about the
        # others.  Explore states the same rule on its own page for the same
        # reason.
        for r in list(self.rows) + [self.title_band]:
            if r is not opened:
                r.close_highlight()
        self.relayout()

    def _on_row_geometry(self):
        self.relayout()

    def relayout(self):
        """Stack the rows from the top, ``SP_XL`` apart.

        Both rows stay: the open one simply gets taller, its panel above its
        own head, which is ``TileRow``'s own arrangement — nothing here has to
        know how tall a panel is.  Two rows and a band come to 542, and the
        page below the header is 576 once the resume block is out of the way,
        so the row that was not clicked never has to be taken away to make
        room for the one that was.
        """
        y = 0
        rows = ([self.title_band] if self.title_band.is_open() else []) \
            + list(self.rows)
        for r in rows:
            r.move(0, y)
            y += r.height() + theme.SP_XL
        self.layout_changed.emit()

    def resizeEvent(self, event):
        """Hand every row the band's own width — §8.5.

        The band is what the page sizes and the rows are what the band sizes.
        A ``QWidget`` resizing does not resize its children, and children clip
        to their parent, so without this a wider page would have grown the band
        and left the rails inside it at 1360 — cut, not merely short.  The
        title band is in the list because it is stacked as their peer and a
        committed title 480 px narrower than the rails beside it is the most
        visible thing this patch could have got wrong.
        """
        super().resizeEvent(event)
        width = self.width()
        self.title_band.set_row_width(width)
        for r in self.rows:
            r.set_row_width(width)
        self.relayout()

    def content_height(self) -> int:
        rows = ([self.title_band] if self.title_band.is_open() else []) \
            + list(self.rows)
        if not rows:
            return 0
        return (sum(r.height() for r in rows)
                + theme.SP_XL * (len(rows) - 1))


# ================================================================== the page

class HomePage(QWidget):
    """Landing page shown the moment the splash disappears.

    Named for the page, not for its position in the boot sequence.  It was
    ``FrontPage`` while it was the only page there was; ``LAYOUT.md`` §16.2
    calls it the home page throughout, and with Explore and Search beside it
    "front" distinguishes nothing.

    The settings button stays a floating overlay child rather than a layout
    item, so that when a video surface eventually fills this page the button
    sits over it instead of taking space from it.  Everything else on the page
    is placed by ``_apply_layout`` too, but for the plainer reason that the
    design is exact at 1440 × 900 and the window cannot be smaller.
    """

    explore_requested = Signal()
    # Emitted and unheard, deliberately — there is nothing to play and no log
    # page.  They exist so that wiring those in is a matter of connecting them,
    # not of reopening this file's paint code.
    log_requested = Signal()
    resume_requested = Signal()
    start_over_requested = Signal()
    top4_clicked = Signal(int)
    #: A title was committed by one of Home's own doors — the Top 4 legend
    #: today (§9.10).  ``MainWindow`` routes it back to this page's band; the
    #: page does not open it directly, so the five doors across two pages all
    #: arrive by one road and none of them is special-cased.
    title_chosen = Signal(str)
    #: The ``TOP 4`` label was pressed — Settings, on the picker (§8.3).  The
    #: page relays and does not act: ``MainWindow`` owns the settings window's
    #: lifetime, and a page that opened windows would be the second place that
    #: knows how (§1).
    top4_settings_requested = Signal()

    # The three that are wired as of §9.12, and the names say what differs
    # between them, because all three end in a watchlist write or a watchlist
    # view.  ``add_requested`` was the resume row's and carried nothing; it is
    # renamed and given a payload, since the window cannot add a title it has
    # not been told the id of (§16.9).
    resume_add_requested = Signal(str)      # the hero's own title
    watchlist_add_requested = Signal()      # open the search popup
    see_all_requested = Signal(str)         # "recently_watched" | "watchlist"
    #: Emitted **after** both rows have been rebuilt, so anything reading them
    #: cannot be woken while they are stale.  ``MainWindow`` refreshes the See
    #: All popup from this rather than from ``profile_changed`` directly: both
    #: would fire on the same write, and which ran first would be decided by
    #: connection order — a removal would repaint the popup from the row it was
    #: removed from and the title would still be there.
    rails_refreshed = Signal()

    # The highlight band's four intents, relayed unchanged (§9.7).  They are
    # prefixed ``title_`` where the page already had a name for something else:
    # ``start_over_requested`` above is the resume hero's, and it carries no
    # payload — two signals of one name with different signatures is the trap
    # §16.3 records against ``SearchBar.returnPressed``.
    title_watch_requested = Signal(str, object)
    title_start_over_requested = Signal(str, object)
    watchlist_toggled = Signal(str)
    person_requested = Signal(str)
    title_log_entry_requested = Signal(str)
    title_tag_toggled = Signal(str, str, bool)
    title_tags_requested = Signal(str)
    #: §24.  ``pictures_wanted`` carries the page's ids **in paint order**,
    #: which is the order the queue fills them in — top rows first, because
    #: that is where the eye already is.  One signal per rail build, never one
    #: per tile.
    pictures_wanted = Signal(tuple)
    title_picture_chosen = Signal(str, int, float, str)
    title_picture_discarded = Signal(str, int, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet(f"background: {theme.SURFACE_PAGE};")
        # Strong focus so Escape reaches keyPressEvent without the user having
        # to click a control first — the same reason ExplorePage takes it.
        self.setFocusPolicy(Qt.StrongFocus)

        # --- header -----------------------------------------------------
        self.settings_button = SettingsButton(self)
        self.explore_button = ExploreButton(self)
        self.explore_button.clicked.connect(self.explore_requested)
        self.log_button = LogButton(self)
        self.log_button.clicked.connect(self.log_requested)
        # Empty until ``refresh_top_4``, for the reason the rails are: the page
        # is built before it is handed anything, and four empty slots is a
        # state a fresh account shows anyway.
        self.top4 = Top4Display((), self)
        self.top4.rank_clicked.connect(self.top4_clicked)
        self.top4.rank_clicked.connect(self._on_top4_rank)
        self.top4.top4_settings_requested.connect(self.top4_settings_requested)

        # --- resume -----------------------------------------------------
        self.resume_block = ResumeBlock(*_RESUME_PLACEHOLDER, parent=self)
        self.resume_block.resume_requested.connect(self.resume_requested)
        self.resume_block.start_over_requested.connect(self.start_over_requested)
        self.resume_block.add_requested.connect(self.resume_add_requested)

        # --- rails ------------------------------------------------------
        # Both are filled by ``refresh_rails`` and both are empty until then:
        # the page is constructed before ``MainWindow`` has anything to give it,
        # and an account with nothing watched and nothing on its watchlist is a
        # state it has to be able to draw anyway.
        self._profile = None
        self._library = None
        self._tags = None
        #: §17's log.  The fourth thing both pages read, and the last to
        #: arrive — until 2026-08-24 neither page held one, which is why the
        #: band's ``Logged`` mark had nothing to ask (§19.1a).
        self._log = None
        # Built on first use, like the log popup: a QProcess wrapper nobody
        # has resumed anything into should not cost the page's construction.
        self._hero_cutter = None
        self.rails = RailsBand(self)
        self.recently_watched_row = None
        #: Which list the first rail is showing — ``RECENTLY_WATCHED_KEY`` or
        #: ``CONTINUE_WATCHING_KEY``.  **The session's, not the profile's**:
        #: it resets to Recently Watched on every launch, because remembering
        #: it would be a new field in ``profiles.json`` and nobody has asked
        #: for one.  ``recently_watched_row`` keeps its name — it is the first
        #: rail's SLOT, whichever list is in it.
        self._first_rail_key = RECENTLY_WATCHED_KEY
        self.watchlist_row = None
        # ``{rail_key: (whole_rail_items, whole_rail_progress_values)}`` — the
        # profile's list BEFORE this page's Adult rule, which is what See All
        # shows.  See ``see_all_items``.
        self._see_all_whole_rails = {}
        self.rails.layout_changed.connect(self._apply_layout)
        # The title band takes the same seven relays and the same three seams
        # a rail's band takes — the helper does not care which it is given,
        # which is the return on building it to look like a row.
        self._relay_highlight(self.rails.title_band)
        self.refresh_rails()

        # The subtitle Facet deletes has nowhere to go in this layout and the
        # libVLC-missing state has nowhere either (§10.5).  Rather than invent
        # a slot for it, ``MainWindow`` sets the window title, and this page
        # keeps the attribute the boot path used to write so nothing breaks
        # while that decision is open.
        self.vlc_notice = ""

        self.settings_button.raise_()
        self._apply_layout()

    # --------------------------------------------------------------- data
    def set_profile(self, profile):
        """Whose watchlist this is.  Called once, by ``MainWindow``.

        ``profile_changed`` is one signal for every kind of edit (§11.3), so
        this repaints on a rename it did not care about — the accepted cost of
        not having five connections and one screen that forgot the fourth.

        The previous profile is disconnected first.  "Called once" describes
        today's ``MainWindow``, not this method: a second call that only added a
        connection would rebuild both rails twice per write, and a write happens
        on every pause during playback.
        """
        if self._profile is not None:
            self._profile.profile_changed.disconnect(self.refresh_rails)
            self._profile.profile_changed.disconnect(self.refresh_top_4)
            self._profile.profile_changed.disconnect(self.refresh_resume)
        self._profile = profile
        if profile is not None:
            profile.profile_changed.connect(self.refresh_rails)
            profile.profile_changed.connect(self.refresh_top_4)
            profile.profile_changed.connect(self.refresh_resume)
        self.refresh_rails()
        self.refresh_top_4()
        self.refresh_resume()

    def set_library(self, library):
        """Where the tiles get their year, runtime and seasons from.

        The two rails' **membership and order are the profile's**, always: what
        is on a watchlist and how recently something was watched are facts only
        ``profiles.json`` holds, and the library is asked nothing but "describe
        this title".  Sorting or sampling either rail here would be answering a
        question nobody asked — that is what Explore's genre rails are for.
        """
        if self._library is not None:
            self._library.library_changed.disconnect(self.refresh_rails)
            self._library.library_changed.disconnect(self.refresh_top_4)
            self._library.library_changed.disconnect(self.refresh_resume)
        self._library = library
        if library is not None:
            library.library_changed.connect(self.refresh_rails)
            library.library_changed.connect(self.refresh_top_4)
            library.library_changed.connect(self.refresh_resume)
        self.refresh_rails()
        self.refresh_top_4()
        self.refresh_resume()

    def refresh_top_4(self):
        """Repaint the Top 4 from the live account's four slots.

        Its own method rather than a line in ``refresh_rails``: a rebuild of
        two `TileRow`s is the expensive half of a profile write and this is a
        repaint of one widget, and the day one of them needs to stop
        happening on ``set_resume`` the split is already there.  The slots are
        described by ``Library.hydrate_all`` — the same call the picker uses —
        so a title reads the same on both screens, and a slot the library no
        longer knows keeps the profile's own title and wash.
        """
        refs = self._profile.top_4() if self._profile is not None else (None,) * 4
        views = [stills.view_for_ref(self._library, r) for r in refs]
        if self._library is None:
            entries = [None if r is None
                       else (r.media_title or r.media_id, r.wash_index, v)
                       for r, v in zip(refs, views)]
        else:
            entries = [None if it is None
                       else (it.title_text or it.media_id, it.wash_index, v)
                       for it, v in zip(self._library.hydrate_all(refs), views)]
        self.top4.set_entries(entries)

    def refresh_rails(self):
        """Rebuild both rails from the live account.

        Ordinary and empty are the same code path.  A fresh account has nothing
        in either list, so both rails draw their head, their rule and an empty
        track — a rail waiting for an entry, which is what it is.

        **An open highlight band survives the rebuild**, and it has to.  This
        method runs on ``profile_changed``, which the band's own ``+`` fires —
        so without this the one control that writes from inside the band would
        destroy the band the moment it was pressed, and the title you were
        reading about would vanish under your cursor.  The band is reopened by
        **media id**, not by index: adding a title moves every tile in the
        watchlist rail along by one, and an index would silently reopen on the
        neighbour.  A title that left the rail it was opened from simply does
        not come back, which is the honest answer to unlisting it.
        """
        reopen = self._open_media_id()
        whole_recently_watched = self._hydrate_whole(
            RECENTLY_WATCHED_RAIL, self._refs(RECENTLY_WATCHED_KEY))
        whole_watchlist = self._hydrate_whole(
            WATCHLIST_RAIL, self._refs(WATCHLIST_KEY))
        whole_continue_watching = Rail(
            CONTINUE_WATCHING_RAIL,
            tuple(it for it in whole_recently_watched.items
                  if self.continues(it)))
        recently_watched = self._without_adult(whole_recently_watched)
        continue_watching = self._without_adult(whole_continue_watching)
        watchlist = self._without_adult(whole_watchlist)
        first_is_continue = self._first_rail_key == CONTINUE_WATCHING_KEY
        first_rail = continue_watching if first_is_continue else recently_watched
        first_other = (RECENTLY_WATCHED_RAIL if first_is_continue
                       else CONTINUE_WATCHING_RAIL)
        # Kept from the SAME hydrate the rows are cut from, so See All is the
        # rail plus what the rail hid and can never be a second opinion about
        # the rest.  The watchlist carries no watched strips on the rail, so
        # it carries none here.
        self._see_all_whole_rails = {
            RECENTLY_WATCHED_KEY: (
                whole_recently_watched.items,
                tuple(self._progress_for(whole_recently_watched))),
            CONTINUE_WATCHING_KEY: (
                whole_continue_watching.items,
                tuple(self._progress_for(whole_continue_watching))),
            WATCHLIST_KEY: (whole_watchlist.items, None),
        }

        self.rails.clear()
        # ``SEE_ALL_ACTION`` and not the literal, since 2026-09-20: the phrase
        # is ``tiles``' and Explore's nine rails print the same one, so one
        # spelling here and another there could not be told apart on screen
        # until they drifted.  ``from_rail`` would put it on both rows anyway;
        # naming it keeps these two lines saying what they do.
        self.recently_watched_row = TileRow.from_rail(
            first_rail, action_label_right=SEE_ALL_ACTION,
            progress_values=self._progress_for(first_rail),
            detail_for=self.title_detail,
            head_alternate=first_other.rail_title)
        self.recently_watched_row.head_alternate_clicked.connect(
            self.swap_first_rail)
        self.watchlist_row = TileRow.from_rail(
            watchlist, action_label_left="Add title +",
            action_label_right=SEE_ALL_ACTION,
            detail_for=self.title_detail)
        # The key of the list ON the rail at press time, so See All unrolls
        # what the head says rather than the slot's first list.
        self.recently_watched_row.action_right_clicked.connect(
            lambda: self.see_all_requested.emit(self._first_rail_key))
        self.watchlist_row.action_right_clicked.connect(
            lambda: self.see_all_requested.emit(WATCHLIST_KEY))
        self.watchlist_row.action_left_clicked.connect(
            self.watchlist_add_requested)
        ids = self.watchlist_ids()
        for row in (self.recently_watched_row, self.watchlist_row):
            self._relay_highlight(row)
            row.set_watchlist(ids)
        self.rails.add_row(self.recently_watched_row)
        self.rails.add_row(self.watchlist_row)
        # §24 — see ``ExplorePage``; both rails are rebuilt on a profile write,
        # so this is the one place either of them can have changed.
        self.refresh_pictures()
        if reopen:
            self._reopen(reopen)
        self._apply_layout()
        self.rails_refreshed.emit()

    def first_rail_key(self) -> str:
        """Which list the first rail is showing — see ``_first_rail_key``."""
        return self._first_rail_key

    def swap_first_rail(self):
        """The faded name in the first rail's head was pressed: show the
        other list.  A full rebuild, so the head, the tiles, the watched
        strips and See All all change together; an open band reopens on its
        title if that title is in the new list, as ``refresh_rails`` says."""
        self._first_rail_key = (RECENTLY_WATCHED_KEY
                                if self._first_rail_key == CONTINUE_WATCHING_KEY
                                else CONTINUE_WATCHING_KEY)
        self.refresh_rails()

    def continues(self, item) -> bool:
        """Does ``item`` belong in Continue Watching?  Ian's two rules,
        2026-10-27:

        - **a series** whose resume point is on an episode OTHER than the
          first one owned.  Left off in episode one is a series sampled, not
          a series under way — whether the stop was ten minutes in or at the
          end of it.  "Episode one" is the first OWNED episode
          (``TitleDetail.first_episode``), because that is where Watch starts
          and the only first episode the app can name; a resume that names no
          file, or a file no longer owned, cannot be placed and stays out.
        - **a film** with a resume point short of
          ``CONTINUE_WATCHING_FILM_CEILING`` of its runtime.  Finishing a film
          already clears its resume (§18.15), so what this removes is the
          stop in the credits.  A film with no runtime cannot be measured and
          stays IN: it has a resume point, and nothing says it is finished.
        """
        if self._profile is None or item is None:
            return False
        media_id = item.media_id
        if getattr(item, "media_kind", "movie") == "tv":
            file_id = self._profile.resume_file_id(media_id)
            if file_id is None or self._library is None:
                return False
            detail = self._library.detail(media_id)
            if detail is None or not detail.episodes:
                return False
            owned = {int(row[3]) for row in detail.episodes}
            first = detail.first_episode()
            return file_id in owned and file_id != int(first[3])
        position_s = self._profile.resume_position(media_id)
        if position_s <= 0:
            return False
        runtime_s = (getattr(item, "runtime_min", None) or 0) * 60
        if runtime_s <= 0:
            return True
        return position_s < CONTINUE_WATCHING_FILM_CEILING * runtime_s

    def suggest_for_watchlist(self, text: str, limit: int | None = None) -> tuple:
        """What ``ADD TITLE +``'s panel may offer — §9.12.

        **The Top 4 picker's scope, minus this page's own Adult rule.**
        ``suggest_titles`` is given no ``scope`` for §9.9's reason: an add is
        not a browse and there is no page state here to obey.  But ``_hydrate``
        removes Adult titles from both rails *unconditionally*, and this page
        offers no control to bring one back — so a bar that could add one would
        put a title on the watchlist that the watchlist rail then refuses to
        draw, which is the "switch wired to nothing" that docstring is about.

        The filter lives **here** and not in ``MainWindow`` because this page
        is what owns the rule.  Two places deciding what is hidden on this page
        is the drift ``UserTags.effective`` exists to prevent.
        """
        if self._library is None:
            return ()
        offered = self._library.suggest_titles(text, limit=limit)
        if self._tags is None:
            return offered
        return tuple(item for item in offered
                     if not self._tags.effective(item.media_id,
                                                 user_tags.ADULT,
                                                 bool(item.is_adult)))

    def rail_row(self, key: str):
        """One of this page's two rows, by the profile's own field name.

        What ``MainWindow`` asks when a ``SEE ALL →`` is pressed — for the
        row's PICTURES.  The popup's *list* is ``see_all_items``: since
        2026-09-17 See All hides nothing, so it is no longer the row's
        contents (§9.12).
        """
        if key in (RECENTLY_WATCHED_KEY, CONTINUE_WATCHING_KEY):
            return self.recently_watched_row
        if key == WATCHLIST_KEY:
            return self.watchlist_row
        return None

    def see_all_items(self, key: str) -> tuple:
        """The WHOLE list behind one rail — nothing hidden.  §9.12.

        **Settled by the user 2026-09-17: "nothing is hidden in the see all
        popups".**  The rail goes on removing Adult titles unconditionally
        (``_hydrate`` says why); See All is where the profile's list is
        shown as the profile holds it.  That is also what makes REMOVE whole: a
        title the rail hid could not be taken off the watchlist from anywhere
        on this page, because the only surface with a bin never drew it.

        One thing is still absent and it is not *hidden*: a ref the library
        cannot describe, which ``Library.hydrate_rail`` drops because there is
        nothing to draw.
        """
        return self._see_all_whole_rails.get(key, ((), None))[0]

    def see_all_progress_values(self, key: str):
        """The watched strips for ``see_all_items(key)``, index for index —
        or ``None`` for a rail that draws none."""
        return self._see_all_whole_rails.get(key, ((), None))[1]

    def rail_title(self, key: str) -> str:
        """The head text, written once in the ``RailSpec`` at the top of this
        module, so the popup's head and the rail's cannot disagree."""
        spec = (RECENTLY_WATCHED_RAIL if key == RECENTLY_WATCHED_KEY
                else CONTINUE_WATCHING_RAIL if key == CONTINUE_WATCHING_KEY
                else WATCHLIST_RAIL if key == WATCHLIST_KEY else None)
        return spec.rail_title if spec is not None else ""

    def watchlist_ids(self) -> frozenset:
        """Every id on the live account's watchlist, as a set.

        The chip's source, on both rails and in both popups.  A ``frozenset``
        rather than a callable for the reason ``TileRow.set_watchlist`` gives:
        ``in_watchlist`` is a linear scan and this is asked once per tile per
        write.
        """
        if self._profile is None:
            return frozenset()
        return frozenset(r.media_id for r in self._profile.watchlist())

    def refresh_resume(self):
        """Put a real title behind the hero, or leave the placeholder alone.

        **The hero had no subject at all**, which is why its ``+`` could not be
        wired: ``ResumeBlock`` was constructed from ``_RESUME_PLACEHOLDER``, a
        tuple of five strings with no ``media_id`` anywhere in it, so there was
        nothing for "add this to the watchlist" to name.

        What it shows now is derived rather than stored, and the derivation is
        the definition: the **most recently watched title that still has a
        resume position**.  ``recently_watched`` is ordered most-recent-first
        and ``resume`` is a dict of positions, so the answer is the first entry
        in one that appears in the other — no new field, no new file, and no
        second opinion about what "resume watching" means.

        **The placeholder is the fallback and is not deleted**, because §13's
        empty state for this band is still open: with nothing to resume the
        block would otherwise be 250 px of nothing, and inventing that answer
        here is a bigger change than the one being made.  It is the last
        placeholder in the app and it now stands only where the truth is
        absent.
        """
        if self.resume_block is None:
            return
        ref = self._resume_ref()
        if ref is None:
            self.resume_block.set_content("", *_RESUME_PLACEHOLDER)
            self.resume_block.hero.set_still_view(None)
            return
        item = (self._library.hydrate(ref) if self._library is not None
                else None)
        title = (getattr(item, "title_text", "") or ref.media_title
                 or ref.media_id)
        wash = (getattr(item, "wash_index", None)
                if item is not None else None)
        position = self._profile.resume_position(ref.media_id)
        # The exact file the position is into (§18.9), when playback recorded
        # one: its episode numbers feed the second line and its OWN duration
        # is the denominator — the file's truth over IMDb's convention.
        entry = self._resume_entry(ref.media_id)
        if entry is not None and (entry.duration_s or 0) > 0:
            duration_s = float(entry.duration_s)
        else:
            duration_s = (getattr(item, "runtime_min", 0) or 0) * 60
        fraction = (min(1.0, position / duration_s) if duration_s > 0 else 0.0)
        # No duration from either source, no remaining — the guard
        # ``_progress_for`` also makes: a series' runtime_min is one
        # episode's, and without a resume file there is no episode to ask.
        remaining = ("%d min left"
                     % max(1, round((duration_s - position) / 60))
                     if duration_s > 0 else "")
        episode_line = entry.episode_text() if entry is not None else ""
        self.resume_block.set_content(
            ref.media_id, title,
            episode_line or getattr(item, "meta_text", "") or "",
            fraction, remaining,
            wash if wash is not None else ref.wash_index)
        self._refresh_hero_still(ref.media_id, position)

    def _resume_ref(self):
        if self._profile is None:
            return None
        for ref in self._profile.recently_watched():
            if self._profile.resume_position(ref.media_id) > 0:
                return ref
        return None

    def _resume_entry(self, media_id: str):
        """The ``PlayEntry`` behind the resume point, or ``None``.

        Looked up only when the profile names a file — a legacy bare-seconds
        entry keeps the old runtime arithmetic rather than paying two
        connections to guess at a copy the profile never chose.
        """
        if self._library is None or self._profile is None:
            return None
        file_id = self._profile.resume_file_id(media_id)
        if file_id is None:
            return None
        entries = self._library.play_entries(media_id, (file_id,))
        return entries[0] if entries else None

    # ------------------------------------------------------- the hero still
    def _refresh_hero_still(self, media_id: str, position_s: float):
        """Put the frame at the resume point behind the hero — §18.9.

        The timestamp is quantised to ``HERO_STILL_QUANT_S`` before it names a
        file: a position moves on every pause, ``stills`` deletes nothing by
        design, and an exact-second cache key would grow a folder forever to
        show frames nobody can tell apart.  Decided with the user 2026-08-24.

        Everything here fails to the wash, silently: the cut is a nicety and
        the hero is already correct without it.
        """
        hero = self.resume_block.hero
        if self._library is None or position_s <= 0:
            hero.set_still_view(None)
            return
        file_id = (self._profile.resume_file_id(media_id)
                   if self._profile is not None else None)
        source = self._library.still_source(media_id, file_id)
        if source is None:
            hero.set_still_view(None)
            return
        at_s = HERO_STILL_QUANT_S * round(position_s / HERO_STILL_QUANT_S)
        if source.duration_s:
            at_s = max(0.0, min(at_s, float(source.duration_s) - 1.0))
        path = source.still_at(at_s)
        if path.is_file():
            hero.set_still_view(stills.StillView(str(path)))
            return
        hero.set_still_view(None)          # the wash, while ffmpeg works
        if self._hero_cutter is None:
            self._hero_cutter = stills.StillCutter(
                self, data_dir=self._library.data_dir())
            self._hero_cutter.finished.connect(self._on_hero_still_cut)
            # ``failed`` deliberately unheard beyond the connection existing:
            # the wash is already showing and there is nowhere on this page
            # for a sentence about ffmpeg (§2 still has no error role).
        self._hero_cutter.set_data_dir(self._library.data_dir())
        self._hero_cutter.cut(source, at_s)

    def _on_hero_still_cut(self, path: str):
        """The frame landed.  One swap, no fade — the still strip's rule."""
        ref = self._resume_ref()
        if ref is None:
            return
        self.resume_block.hero.set_still_view(stills.StillView(str(path)))

    def _open_media_id(self) -> str:
        """Which title the open band is describing, if any."""
        row = self.rails.open_row()
        return row.open_media_id() if row is not None else ""

    def _reopen(self, media_id: str):
        for row in (self.recently_watched_row, self.watchlist_row):
            for tile in row.tiles:
                if getattr(tile.item, "media_id", None) == media_id:
                    row.set_open(tile.index)
                    return

    # ------------------------------------------------- the highlight band
    #
    # Both pages do exactly this, identically, and that is the point.  §9.7
    # forbids a page special-casing what a tile click does; relaying four
    # signals unchanged is not that, and a page-side ``if`` on which rail the
    # click came from would be.

    def title_detail(self, media_id):
        """Describe one title for the band: the library's four extra reads,
        plus the two facts only the profile holds.

        The profile half is folded in **here** rather than in ``Library``
        because §10.2 refuses to ``ATTACH`` a profile to the library — a
        watchlist and a resume position have a different lifetime and a
        different recovery story from the matches.
        """
        if self._library is None:
            return None
        detail = self._library.detail(media_id)
        if detail is None or self._profile is None:
            return detail
        return detail.with_profile(
            in_watchlist=self._profile.in_watchlist(media_id),
            resume_s=self._profile.resume_position(media_id),
            resume_file_id=self._profile.resume_file_id(media_id))

    def _on_top4_rank(self, rank: int):
        """A Top 4 slot was pressed — the legend words or the triangle.

        **``top4_clicked`` is kept and still goes nowhere**, which is not an
        oversight: it is the block's own event and something else may yet want
        it.  This is a second listener on the same signal, not a replacement,
        so the block still knows nothing about bands.

        Rank is 1-based and positional — an empty slot 2 is still slot 2
        (§11.2) — so an empty one answers no title and opens nothing.
        """
        refs = self._profile.top_4() if self._profile is not None else ()
        ref = refs[rank - 1] if 0 < rank <= len(refs) else None
        media_id = str(getattr(ref, "media_id", "") or "") if ref else ""
        if media_id:
            self.title_chosen.emit(media_id)

    def show_title(self, media_id: str):
        """Open the band on one title — §9.10.  ``ExplorePage.show_title``'s
        twin, and identical on purpose (§9.7): both pages relay the band's
        intents identically, so both pages raise the band identically too.

        A title the library does not hold opens nothing rather than an empty
        band — ``Library.item`` says so.
        """
        item = None if self._library is None else self._library.item(media_id)
        self.rails.title_band.open_on(
            item, self.title_detail(media_id) if item is not None else None)


    # ------------------------------------------------------------ §24 pictures
    def apply_pictures(self, views) -> None:
        """Hand every row its pictures.  **A repaint, never a rebuild.**

        ``refresh_watchlist``'s twin, and the argument is the same one §9.12
        settled: a fact this page shows on up to a hundred tiles has to stay
        current, and the way to keep it current is to hand the rows a container
        and let them repaint.  Rebuilding would re-sample ``RailPool`` and
        reshuffle the page because one frame finished cutting.
        """
        for row in self._picture_rows():
            row.set_pictures(views)

    def apply_picture(self, media_id: str, view) -> None:
        """One title's picture, on every row that happens to hold it.

        Broadcast rather than targeted because the same film legitimately sits
        in more than one rail at once — a genre row and the watchlist, or two
        of Explore's nine — and a picture that appeared on one of them and not
        the other would read as a bug in the rail, not in the queue.
        """
        for row in self._picture_rows():
            row.set_picture_for(media_id, view)

    def picture_media_ids(self) -> tuple:
        """Every title on this page, **in paint order**, without duplicates.

        Paint order is the queue's priority order, which is why it is not
        sorted or de-duplicated into a set: the top rail is what the eye is on
        and it should fill first.
        """
        seen = set()
        out = []
        for row in self._picture_rows():
            for item in row.items():
                media_id = getattr(item, "media_id", "")
                if media_id and media_id not in seen:
                    seen.add(media_id)
                    out.append(media_id)
        return tuple(out)

    def refresh_pictures(self) -> None:
        """Ask for what this page is showing.  One signal, not one per tile."""
        self.pictures_wanted.emit(self.picture_media_ids())

    def _picture_rows(self) -> tuple:
        return tuple(r for r in (self.recently_watched_row, self.watchlist_row)
                     if r is not None)

    def _relay_highlight(self, row):
        row.watch_requested.connect(self.title_watch_requested)
        row.start_over_requested.connect(self.title_start_over_requested)
        row.watchlist_toggled.connect(self.watchlist_toggled)
        row.person_requested.connect(self.person_requested)
        row.log_entry_requested.connect(
            self.title_log_entry_requested)
        row.tag_toggled.connect(self.title_tag_toggled)
        row.tags_requested.connect(self.title_tags_requested)
        row.picture_chosen.connect(self.title_picture_chosen)
        row.picture_discarded.connect(self.title_picture_discarded)
        row.set_tags_for(self.title_tags)
        row.set_logged_for(self.title_logged)
        row.set_strip_source_for(self.title_strip_source)

    def _refs(self, collection: str) -> tuple:
        if self._profile is None:
            return ()
        return tuple(getattr(self._profile, collection)())

    def _hydrate_whole(self, spec, refs):
        """One of the profile's lists, described by the library and cut by
        nothing — what See All shows, and what the rail is cut from."""
        if self._library is None:
            return Rail(spec, ())
        return self._library.hydrate_rail(spec, refs)

    def _hydrate(self, spec, refs):
        """Both RAILS, with adult titles removed — **unconditionally**.

        **The rails only.**  See All shows the whole list since 2026-09-17
        (``see_all_items``); everything below is about the two rows — and about
        ``remote_server``'s ``/home``, which calls this for the same two rails.

        Settled by the user 2026-08-24 and it is a real asymmetry with Explore,
        so it is written down rather than inferred: Explore offers Hide → Adult
        as a control that starts marked, and this page offers no control at
        all.  The reason is the Modify mark.  ``TileRow`` owns the highlight
        band and this page's rails are ``TileRow``s, so the mark is here too —
        and a control that marks a title Adult on the home page and leaves it
        sitting there would be a switch wired to nothing.  Explore's Hide is
        the way back for a mis-tick; this page has no way *in*.

        The claim is applied in Python and not in SQL because these two rails
        are not a ``LibraryQuery`` at all — they are the profile's own lists,
        hydrated one id at a time.  ``UserTags.effective`` is the same three
        lines the ``CASE`` in ``library.py`` runs, deliberately: a page that
        decided this differently from the query would hide a different set of
        titles from the one Explore counts.
        """
        return self._without_adult(self._hydrate_whole(spec, refs))

    def _without_adult(self, rail):
        """``_hydrate``'s cut, on a rail already hydrated — so ``refresh_rails``
        can keep the whole list for See All without describing it twice."""
        if self._tags is None:
            return rail
        kept = tuple(item for item in rail.items
                     if not self._tags.effective(item.media_id,
                                                 user_tags.ADULT,
                                                 bool(item.is_adult)))
        return rail if len(kept) == len(rail.items) else Rail(rail.spec, kept)

    # ------------------------------------------------------------- the claims
    def set_tags(self, tags):
        """The third thing both pages read — ``MainWindow``, once."""
        if self._tags is not None:
            self._tags.tags_changed.disconnect(self._on_tags_changed)
        self._tags = tags
        if tags is not None:
            tags.tags_changed.connect(self._on_tags_changed)
        self.refresh_rails()

    def _on_tags_changed(self, tag_name: str):
        """Rebuild for a shadow tag, repaint for a plain one — ``ExplorePage``
        makes the same split and gives the reason.  ``refresh_rails`` reopens
        the band by media id, so a title that is still here keeps its band and
        one that has just been marked Adult does not come back.

        **A third case landed 2026-08-24 (§20) and it is this page's alone.**
        A claim on an IMDb genre changes a library fact the band *prints* — the
        meta line's first three genres — while changing nothing this page
        filters on, because this page filters on nothing. Explore rebuilds its
        rails for the same claim and gets the new line for free; here the band
        has to be asked to describe the title again, or that line would go on
        stating the catalogue's answer directly under the control that had just
        changed it."""
        shadow = (not tag_name
                  or (self._tags is not None and self._tags.is_shadow(tag_name)))
        if shadow:
            self.refresh_rails()
            return
        genre = (self._tags is not None
                 and self._tags.is_structural(tag_name))
        for row in (self.recently_watched_row, self.watchlist_row):
            if row is not None:
                if genre:
                    row.refresh_detail()
                row.refresh_tags()

    # --------------------------------------------------------------- the log
    def set_user_log(self, log):
        """The fourth thing both pages read — ``MainWindow``, once (§19.1a).

        This page held no reference to the log at all until 2026-08-24, which
        is why the band's ``Logged`` mark was hollow over every title on both
        pages: there was nothing for it to ask.  The connection is this page's
        own, for ``set_library``'s reason — the window knows *when* the log
        moved and only the page knows what that costs it, which here is one
        repaint of one mark.

        The old log is disconnected first.  "Called once" is a claim about
        today's ``MainWindow`` and not a property of this method.
        """
        if self._log is not None:
            self._log.log_changed.disconnect(self.refresh_logged)
        self._log = log
        if log is not None:
            log.log_changed.connect(self.refresh_logged)
        for row in (self.recently_watched_row, self.watchlist_row):
            if row is not None:
                row.set_logged_for(self.title_logged)
        self.refresh_logged()

    def title_logged(self, media_id: str) -> bool:
        """Has this title got a log entry — ``ExplorePage.title_logged`` is the
        same method, and the identity is the point, exactly as it is for
        ``title_tags`` and ``title_detail`` (§9.7).

        ``is_logged`` and **not** ``logged_library_ids``: the first is truthful
        per title and the second deliberately drops manual entries, which are
        two different questions and now have two names (§19.1, Decision 1).
        """
        if self._log is None or self._profile is None or not media_id:
            return False
        return self._log.is_logged(self._profile.live_account_id(), media_id)

    def refresh_logged(self):
        """Repaint the open band's mark.  Never rebuild — nothing on a tile
        shows the log, so there is nothing else to move."""
        for row in (self.recently_watched_row, self.watchlist_row):
            if row is not None:
                row.refresh_logged()

    def title_tags(self, media_id: str):
        """What the band's Modify mark paints from — ``ExplorePage.title_tags``
        is the same method, and the identity is the point (§9.7)."""
        if self._tags is None:
            return None
        return TagView(claims=self._tags.claims(media_id),
                       rows=self._tags.menu_rows(media_id))

    def title_strip_source(self, media_id: str, file_ids=()):
        """Which file the band's five frames are cut from —
        ``ExplorePage.title_strip_source`` is the same method, for the fourth
        time and for the same reason (§9.7).

        ``file_ids`` is the selected bubble's, so the strip follows the format
        the user picked; empty means the library chooses, the same way WATCH
        does — which is the point of it being one call into ``Library``.
        """
        if self._library is None or not media_id:
            return None
        return self._library.strip_source(media_id, file_ids)

    def _progress_for(self, rail) -> list:
        """The watched strip, one entry per tile, ``None`` where there is none.

        Drawn **only where the profile holds a resume position**.  A title in
        Recently Watched with no position was finished, and a full bar on every
        finished film would make the strip mean "this is a film" rather than
        "you are part way through it".

        The duration is the *title's* runtime, which for a series is one
        episode's and therefore wrong — but a series with a resume position also
        has an episode, and until playback exists there is no episode to ask.
        Guarded rather than approximated: no runtime, no strip.
        """
        if self._profile is None:
            return []
        out = []
        for item in rail.items:
            position = self._profile.resume_position(item.media_id)
            runtime_s = (item.runtime_min or 0) * 60
            out.append(min(1.0, position / runtime_s)
                       if position > 0 and runtime_s > 0 else None)
        return out

    # ------------------------------------------------------------- geometry
    def rails_y(self) -> int:
        """Top of the rails band — higher while a highlight is open.

        See this module's docstring: 376 px of open row does not fit under the
        resume block, and no rearrangement of §7's bands makes it fit, so the
        band takes the resume block's space rather than clipping or scrolling.
        Both rows survive that move; only the resume block gives way.
        """
        return (theme.HOME_RAILS_OPEN_Y if self.rails.any_open()
                else theme.HOME_RAILS_Y)

    def _apply_layout(self):
        self.settings_button.move(theme.HOME_HEADER_Y, theme.HOME_HEADER_Y)

        # The PAIR centres on EXPLORE_CENTER_X, and both hang from y 0 — the two
        # objects in the app that break the SP_PAGE margin, deliberately
        # (``theme`` §8.2).  Explore leads, because it is the page's primary way
        # out and reading order on this row is left to right.
        tab_x = round(theme.EXPLORE_CENTER_X - theme.TAB_PAIR_W / 2.0)
        self.explore_button.move(tab_x, 0)
        self.log_button.move(tab_x + theme.TAB_W + theme.TAB_GAP, 0)

        # Right-aligned to the content box's right edge, which is the one thing
        # in the header that follows the window rather than the reference.
        self.top4.move(self.width() - theme.SP_PAGE - self.top4.width(),
                       theme.HOME_HEADER_Y)

        # The hero is 272 in a 250 band, so the block is centred on the band and
        # bleeds 11 px into each SP_3XL spacer (``theme`` §8.7).
        self.resume_block.move(
            theme.SP_PAGE,
            round(theme.HOME_RESUME_Y + (theme.BAND_RESUME - theme.HERO_SIZE) / 2))

        open_row = self.rails.any_open()
        self.resume_block.setVisible(not open_row)

        top = self.rails_y()
        # The content box, measured from the WINDOW rather than taken from
        # ``CONTENT_W``.  The Top 4 block three lines above has always placed
        # itself from ``self.width()``; the rails did not, so on any window
        # wider than 1440 the two disagreed — 480 px at 1920 — with the block
        # on the frame's edge and the rails stopping where the artboard ended.
        self.rails.setGeometry(theme.SP_PAGE, top,
                               max(0, self.width() - 2 * theme.SP_PAGE),
                               max(0, self.height() - top))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_layout()

    # **There is deliberately no ``Escape`` handler here.**  This method used
    # to close an open highlight band, and it was removed on 2026-08-23 with
    # §8.1: a band is dismissed by the tile that opened it and by nothing else.
    # Two reasons it is a deletion rather than a gap.  ``ExplorePage`` never
    # had the branch — there Escape shuts a flyout or leaves for Home — so
    # Escape with a band open meant two different things on the two pages, and
    # the pages now agree.  And the band has a ``WATCH`` button in it: a key
    # that silently throws away the thing you were reading is a worse bargain
    # once there is something in it to read.


# --------------------------------------------------------------- placeholders
# Deleted, not edited, as each piece of data lands.  The name is obviously not
# a title for the same reason Explore's were: nothing downstream should ever
# start treating one as a fixture to match against.  The integer is a wash
# index — §6 resolves it to a fixed hue and motif.

# title, episode line, fraction watched, time remaining, wash index
_RESUME_PLACEHOLDER = ("Placeholder Title",
                       "Season 2 · Episode 4 — “Placeholder”",
                       0.62, "47 min left", 4)

# The rail tables and ``_TOP4_PLACEHOLDER`` are **gone** — the rails and the
# Top 4 read the live account now.  ``_RESUME_PLACEHOLDER`` is the last one in
# the app, and it stays by decision: the hero needs playback to have anything
# true to say, and a destination (§13) before it is worth wiring.
