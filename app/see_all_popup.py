"""The See All popup: a rail unrolled into a grid, and the remove mode in it.

``LAYOUT.md`` §9.12.  What the right-hand text action in a home rail head
raises — one class for both rails, differing only in what it is handed, which
is ``TileRow``'s own argument: Recently Watched and Watchlist differ by a mark
and a count, and the moment they are two classes the next difference is free.

It is the app's **fourth** modal surface, after ``ConfirmPanel``,
``LogEntryPopup`` and ``ModifyPopup``, and it is drawn the same way and for the
same reason: §6 records that no OS-drawn surface appears anywhere in this
program, so a ``QDialog`` here would be the first.  Escape and the scrim
dismiss it.

**Seven tiles across, and the seven is ``TILE_VISIBLE``.**  Everything else in
§8.14 follows from that one derivation.

That seven was chosen because it is what a rail row showed before it clipped,
so the popup read as the rail unrolled.  **Since 2026-08-27 that is no longer
what a rail shows**: the rails follow the window and a maximised one holds nine
or more, while this popup is a fixed-size modal that ``theme.py`` asserts fits
inside ``CONTENT_W``.  The seven stays — a popup that grew with the frame would
be a different surface with a different argument — but it is now a settled
width of its own, not a mirror.  **Do not "restore" the link by making this
follow ``rail_metrics``.**

**The list is the one the row already has.**  ``TileRow`` builds a
``MediaTile`` for every item and shows seven; the popup is handed the same
sequence, so there is no second hydration and no path by which the popup and
the rail can describe a title differently.

**A click travels; it does not open a band.**  §9.7 puts "only one band open at
a time" on ``RailsBand`` and states the same rule separately on
``ExplorePage``.  A band in here would be a THIRD owner of that rule, and it
would have to coordinate with the two rails this popup is covering.  That is
legal under §9.7's actual prohibition, which forbids a *page* special-casing
what a tile click does: ``MediaTile`` emits ``clicked(index)`` and it is
``TileRow`` that decides to open a band, and a grid is not a ``TileRow``.

**And it writes nothing.**  Remove mode emits ``remove_requested`` and the
window writes; the grid repaints when ``profile_changed`` comes back.  §10.4
without exception, and the exception is tempting here because dropping the tile
locally is one line and looks identical until the write fails.
"""

import random

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import theme
from .tiles import MediaTile
from .widgets import (FacetButton, TextAction, diamond, draw_text, panel,
                      text_width, triangle)


def spin_delay_ms(moves_left: int, cruise_ms: int) -> int:
    """How long the light holds before its next move, ``moves_left`` to go.

    Flat at ``cruise_ms`` until the last ``SEEALL_SPIN_EASE_MOVES``, then a
    quadratic climb that ends at exactly ``SEEALL_SPIN_SLOW_MS`` on the final
    move.  Quadratic rather than linear because a linear ease spends its first
    few moves barely slower than the cruise, and the eye reads that as the
    spin stopping abruptly at the end rather than winding down.
    """
    ease = theme.SEEALL_SPIN_EASE_MOVES
    if moves_left > ease:
        return int(cruise_ms)
    t = (ease - max(1, moves_left) + 1) / float(ease)
    return int(round(cruise_ms + (theme.SEEALL_SPIN_SLOW_MS - cruise_ms) * t * t))


def spin_cruise_ms(total_moves: int) -> int:
    """The cruise step for a spin of ``total_moves`` — the budget in §8.19."""
    cruise_moves = max(1, total_moves - theme.SEEALL_SPIN_EASE_MOVES)
    return int(max(theme.SEEALL_SPIN_FLOOR_MS,
                   min(theme.SEEALL_SPIN_FAST_MS,
                       theme.SEEALL_SPIN_SWEEP_MS // cruise_moves)))


class SpinDiamond(FacetButton):
    """The spin's control: a small diamond with a die's three pips across it.

    **A diamond, not a hexagon or a text action.**  It is a one-glyph control
    with no label, which is what §4 gives the diamond; and a die's three face
    is three pips on a diagonal — which, on a square stood on its point, is
    three pips straight across.  The shape is the die.  The pips are diamonds
    too, because §4 has no circle to spare and the tile chip already spent the
    one it allows.

    **Drawn at ``SEEALL_SPIN_D`` 26, hit at ``HIT_MIN`` 44.**  The head is
    ``RAIL_HEAD_H`` 18 tall and a 44 diamond in it would out-shout the name;
    the widget is still 44 square and hit-tests the 44 diamond, so the floor
    holds where it matters, under the pointer.

    **Not in ``_GLYPHS``**: one caller, the bin's and the gear's rule (§6).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(theme.HIT_MIN, theme.HIT_MIN)
        self.setAccessibleName("Spin for a title")

    def face_rect(self) -> QRectF:
        d = theme.SEEALL_SPIN_D
        return QRectF((self.width() - d) / 2.0, (self.height() - d) / 2.0, d, d)

    def hitButton(self, pos):
        return diamond(QRectF(self.rect())).containsPoint(QPointF(pos),
                                                          Qt.OddEvenFill)

    def paint_body(self, p: QPainter):
        box = self.face_rect()
        inset = self.body_inset()
        live = self.isEnabled()
        hot = self.hot and live
        p.setPen(QPen(QColor(theme.ACCENT_BASE) if hot
                      else QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL_HOVER if hot
                                 else theme.SURFACE_CONTROL)))
        p.drawPolygon(diamond(box, inset))
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            # Outside the face rather than inside it: at 26 px an inner ring
            # would crowd the pips, and the 44 box has the room.
            p.drawPolygon(diamond(box, inset - 3))
        # Disabled drops to the track tint, IconDiamondButton's rule: the
        # control is still there in remove mode, it just is not what a press
        # does right now.
        ink = self.ink() if live else QColor(*theme.LINE_TRACK_RGBA)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(ink))
        cx, cy = box.center().x(), box.center().y()
        pip = theme.SEEALL_SPIN_PIP
        for k in (-1, 0, 1):
            x = cx + k * theme.SEEALL_SPIN_PIP_STEP
            p.drawPolygon(diamond(QRectF(x - pip / 2.0, cy - pip / 2.0,
                                         pip, pip)))


class TileGrid(QWidget):
    """The clipped viewport, the strip inside it, and the wheel that moves it.

    Deliberately **not** a ``QScrollArea``, for ``ResultsView``'s reason: a
    platform scrollbar both duplicates the cue and puts unstyled chrome on a
    surface that is otherwise nothing but painted shapes.  The viewport clips
    its own content widget and the wheel moves it — the same three methods, and
    the same ``angleDelta().y()`` step, so the two scrolling surfaces in the
    app cannot end up feeling different.

    **The cue is a cut row**, which is the eighth tile's argument turned ninety
    degrees.  ``SEEALL_VIEW_H`` is deliberately not a whole number of rows, so
    a fifth row shows ``SEEALL_PEEK`` 44 of its thumbnail and nothing else.  A
    list short enough to fit draws no cut row and needs no cue, which is the
    cue effacing itself rather than a special case.

    It holds the remove mode, and it is the only object that knows a tile click
    can mean two things.
    """

    title_chosen = Signal(str)          # travel — the popup's ordinary verb
    remove_requested = Signal(str)      # remove mode only
    spin_landed = Signal(str)           # the spin stopped on this media_id

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(theme.SEEALL_GRID_W, theme.SEEALL_VIEW_H)
        self._scroll = 0
        self._remove = False
        self._strip = QWidget(self)
        self._strip.move(0, 0)
        self.tiles = []

        # The spin (§9.12).  One single-shot timer re-armed after every move,
        # not a repeating one, because every interval in the ease is
        # different.  PreciseTimer because Windows' coarse default rounds a
        # 16 ms step to its own 15.6 ms tick unevenly and the cruise stutters.
        self._spin_timer = QTimer(self)
        self._spin_timer.setSingleShot(True)
        self._spin_timer.setTimerType(Qt.PreciseTimer)
        self._spin_timer.timeout.connect(self._spin_move)
        self._spin_lit = -1             # the tile carrying the light, or -1
        self._spin_moves_total = 0
        self._spin_moves_made = 0
        self._spin_cruise = theme.SEEALL_SPIN_FAST_MS

    # ------------------------------------------------------------------ data
    def set_items(self, items, progress_values=None):
        """Rebuild the grid.  Called on open and on a profile write.

        The tiles are **destroyed and rebuilt** rather than reused: a removal
        closes the grid up by one, so every tile after it would have to be
        handed a different item anyway, and reusing widgets to save that is an
        optimisation with a stale-``item`` bug inside it.

        **A spin in flight is stopped; a landed one survives** if its title is
        still in the list.  A rebuild mid-spin would leave the timer walking a
        list it was not counted against.  A landed light is the answer the
        user asked for, and a profile write elsewhere should not take it away.
        """
        keep = self.spin_landed_media_id()
        self._spin_timer.stop()
        self._spin_lit = -1
        for t in self.tiles:
            t.setParent(None)
            t.deleteLater()
        self.tiles = []
        for i, item in enumerate(items):
            t = MediaTile(i, item, self._strip,
                          progress=(progress_values[i] if progress_values
                                    else None))
            t.set_remove_mode(self._remove)
            t.move((i % theme.SEEALL_COLS) * theme.TILE_PITCH,
                   (i // theme.SEEALL_COLS) * theme.SEEALL_ROW_PITCH)
            t.clicked.connect(self._on_tile)
            t.show()
            self.tiles.append(t)
        if keep and keep in self.media_ids():
            self._spin_light(self.media_ids().index(keep))
        rows = (len(self.tiles) + theme.SEEALL_COLS - 1) // theme.SEEALL_COLS
        self._strip.setFixedSize(
            theme.SEEALL_GRID_W,
            max(theme.SEEALL_VIEW_H,
                max(0, rows * theme.SEEALL_ROW_PITCH - theme.SP_XL)))
        self.set_scroll(self._scroll)

    def set_watchlist(self, ids):
        ids = ids or frozenset()
        for t in self.tiles:
            t.set_in_watchlist(getattr(t.item, "media_id", "") in ids)

    def set_pictures(self, views):
        """Hand every tile its picture — ``{media_id: stills.StillView}``.

        ``TileRow.set_pictures``'s shape, and it blanks a title absent from
        ``views`` for the same reason.  **The grid does not resolve pictures
        itself**: See All is handed the row's own views so the two surfaces
        cannot show one title two ways, and a person's list is resolved by the
        window, which is the only thing that knows where the store is.
        """
        views = views or {}
        for t in self.tiles:
            t.set_picture(views.get(getattr(t.item, "media_id", "")))

    def set_picture_for(self, media_id: str, view):
        """One title's picture landed or went — ``TileRow.set_picture_for``."""
        for t in self.tiles:
            if getattr(t.item, "media_id", "") == media_id:
                t.set_picture(view)

    def media_ids(self) -> tuple:
        return tuple(getattr(t.item, "media_id", "") or "" for t in self.tiles)

    def set_remove_mode(self, on: bool):
        self._remove = bool(on)
        # The spin's light is a tile's selected mark, and in remove mode that
        # mark is drawn destructive — a red box the user did not point at.
        if self._remove:
            self.clear_spin()
        for t in self.tiles:
            t.set_remove_mode(self._remove)

    def remove_mode(self) -> bool:
        return self._remove

    # -------------------------------------------------------------- scrolling
    def max_scroll(self) -> int:
        return max(0, self._strip.height() - theme.SEEALL_VIEW_H)

    def scroll_value(self) -> int:
        return self._scroll

    def set_scroll(self, value: int):
        value = max(0, min(int(value), self.max_scroll()))
        moved = value != self._scroll
        self._scroll = value
        self._strip.move(0, -value)
        if moved:
            self._sync_hover()

    def _sync_hover(self):
        """Recompute what the pointer is over after the strip has moved.

        **Qt does not fire ``enterEvent`` for a widget that moves under a
        stationary pointer**, so without this the accent hairline stays on the
        tile that *was* under the cursor — and in remove mode that is a tile
        armed for deletion that is no longer the one being pointed at.
        ``FlyoutMenu.wheelEvent`` already does this and says why; this is the
        second caller, and a removal in ``SeeAllPopup`` is the third.
        """
        pos = self._strip.mapFromGlobal(self.cursor().pos())
        inside = self.rect().contains(self.mapFromGlobal(self.cursor().pos()))
        for t in self.tiles:
            t.set_hover(inside and t.geometry().contains(pos))

    def wheelEvent(self, event):
        self.set_scroll(self._scroll - event.angleDelta().y())
        event.accept()

    # ------------------------------------------------------------------ spin
    def start_spin(self) -> int:
        """Run the light down the grid from the top and land on a random tile.

        Returns the index it will land on, or -1 when there is nothing to spin
        over.  **Every press restarts from the first tile** — a second press
        mid-spin is a fresh draw, not a nudge to the one in flight.

        The light moves one tile at a time, in reading order, wrapping to the
        top: ``target + 1`` moves land it on ``target`` on the first pass, and
        a short list laps whole until it has run ``SEEALL_SPIN_MIN_MOVES``, so
        a three-title watchlist still spins rather than twitching.

        The light is the tile's **selected** mark — the accent ``BORDER_W``
        hairline and accent title §9.7 gave a tile with its band open.  A grid
        opens no band, so in here that mark had no other meaning to clash with.
        """
        n = len(self.tiles)
        if not n or self._remove:
            return -1
        self._spin_timer.stop()
        self._spin_light(-1)
        target = self._draw_spin_target(n)
        moves = target + 1
        while moves < theme.SEEALL_SPIN_MIN_MOVES:
            moves += n
        self._spin_moves_total = moves
        self._spin_moves_made = 0
        self._spin_cruise = spin_cruise_ms(moves)
        self._spin_move()
        return target

    def _draw_spin_target(self, n: int) -> int:
        """The draw, alone in one method so a check can pin it (the random-draw
        trap: a check that draws fails on the draw, never on a defect)."""
        return random.randrange(n)

    def _spin_move(self):
        n = len(self.tiles)
        if not n or self._spin_moves_total <= 0:
            self._spin_timer.stop()
            return
        index = self._spin_moves_made % n
        self._spin_light(index)
        self._spin_reveal(index)
        self._spin_moves_made += 1
        left = self._spin_moves_total - self._spin_moves_made
        if left <= 0:
            self._spin_moves_total = 0
            media_id = getattr(self.tiles[index].item, "media_id", "") or ""
            self.spin_landed.emit(media_id)
            return
        self._spin_timer.start(spin_delay_ms(left, self._spin_cruise))

    def _spin_light(self, index: int):
        if 0 <= self._spin_lit < len(self.tiles):
            self.tiles[self._spin_lit].set_selected(False)
        self._spin_lit = index if 0 <= index < len(self.tiles) else -1
        if self._spin_lit >= 0:
            self.tiles[self._spin_lit].set_selected(True)

    def _spin_reveal(self, index: int):
        """Scroll just enough that the lit tile is whole in the viewport.

        Just enough, not centred: centring would scroll on every move of every
        row, and a grid that slides the whole time hides the light it is
        following.  This moves once per row, and once back to the top on a lap.
        """
        top = (index // theme.SEEALL_COLS) * theme.SEEALL_ROW_PITCH
        bottom = top + theme.RAIL_TRACK_H
        if top < self._scroll:
            self.set_scroll(top)
        elif bottom > self._scroll + theme.SEEALL_VIEW_H:
            self.set_scroll(bottom - theme.SEEALL_VIEW_H)

    def stop_spin(self):
        """Freeze the light where it is.  Closing the popup calls this, so a
        hidden grid is not left re-arming a timer every few ms."""
        self._spin_timer.stop()
        self._spin_moves_total = 0

    def clear_spin(self):
        self.stop_spin()
        self._spin_light(-1)

    def spinning(self) -> bool:
        return self._spin_timer.isActive()

    def spin_lit_index(self) -> int:
        return self._spin_lit

    def spin_landed_media_id(self) -> str:
        """The title the spin came to rest on — empty while it is moving."""
        if self.spinning() or self._spin_moves_total > 0 or self._spin_lit < 0:
            return ""
        return getattr(self.tiles[self._spin_lit].item, "media_id", "") or ""

    # ----------------------------------------------------------------- clicks
    def _on_tile(self, index: int):
        if not (0 <= index < len(self.tiles)):
            return
        media_id = getattr(self.tiles[index].item, "media_id", "") or ""
        if not media_id:
            return
        if self._remove:
            self.remove_requested.emit(media_id)
            return
        self.title_chosen.emit(media_id)


class SeeAllPopup(QWidget):
    """The scrim, one 1186 × 676 ``panel()``, a rail head and a grid.

    The head is structurally the Watchlist RAIL head: a bullet, a name, a
    left-hand thing, the rule, and a right-hand text action.  One shape on two
    surfaces, so the popup announces which rail opened it without a second
    idiom.  The count sits where the rail's left action does; ``REMOVE`` sits
    where ``SEE ALL →`` does.

    **The mode does not survive a close.**  A popup that reopened armed would
    be a mode you can forget you are in, and the only thing that would tell you
    is a grid of red you had stopped looking at.
    """

    closed = Signal()
    title_chosen = Signal(str)
    remove_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self._name = ""
        self._count = 0
        self._removable = False

        self.grid = TileGrid(self)
        self.grid.title_chosen.connect(self._on_chosen)
        self.grid.remove_requested.connect(self.remove_requested)

        # ``REMOVE`` / ``DONE``, and a TextAction rather than a hexagon.  A
        # control with no surface normally cannot show that it is ON — and here
        # it does not have to, because 128 tiles carrying bins are the state.
        # What the control has to say is the way OUT, which is its label; and
        # the underline takes the mode's own hue, so the one thing that turned
        # red is the thing that turned red on.
        self.remove_action = TextAction("Remove", self)
        self.remove_action.clicked.connect(self.toggle_remove_mode)
        self.remove_action.hide()

        # The spin, beside the count it spins over.  Watchlist only, with
        # REMOVE: a watchlist is the list of things you mean to watch, and
        # "pick one for me" is a question asked of that list and no other.
        self.spin_button = SpinDiamond(self)
        self.spin_button.clicked.connect(self.grid.start_spin)
        self.spin_button.hide()

        self.hide()

    # ------------------------------------------------------------------ data
    def open_on(self, name: str, items, watchlist_ids=frozenset(),
                progress_values=None, removable: bool = False,
                picture_views=None):
        self._name = name or ""
        self._removable = bool(removable)
        # A fresh open is a fresh question: the last landing does not reopen.
        self.grid.clear_spin()
        self.spin_button.setVisible(self._removable)
        self.grid.set_remove_mode(False)
        self.remove_action.set_label("Remove")
        self.remove_action.set_tone(theme.ACCENT_BASE)
        self.remove_action.setVisible(self._removable)
        self.set_items(items, watchlist_ids, progress_values, picture_views)
        self.grid.set_scroll(0)

    def set_items(self, items, watchlist_ids=frozenset(),
                  progress_values=None, picture_views=None):
        """Refill from the profile — on open, and on every write coming back.

        ``picture_views`` rides with the items because the tiles are rebuilt
        here, and a rebuilt tile knows nothing: a grid that waited for the
        next ``picture_ready`` would open on a page of washes under a rail of
        pictures, which is exactly the disagreement §9.12 forbids.
        """
        items = tuple(items)
        self._count = len(items)
        self.grid.set_items(items, progress_values)
        self.grid.set_watchlist(watchlist_ids)
        self.grid.set_pictures(picture_views)
        self.spin_button.setEnabled(self._count > 0
                                    and not self.grid.remove_mode())
        self._layout()
        self.update()

    def name(self) -> str:
        return self._name

    def count(self) -> int:
        return self._count

    def remove_mode(self) -> bool:
        return self.grid.remove_mode()

    def toggle_remove_mode(self):
        on = not self.grid.remove_mode()
        self.grid.set_remove_mode(on)
        self.spin_button.setEnabled(self._count > 0 and not on)
        # DONE names the way out; the underline names the mode.  The label is
        # what changes on a PRESS, which is not the thing §9.7 turned down for
        # ``LoggedButton`` — that was a label changing under the CURSOR.
        self.remove_action.set_label("Done" if on else "Remove")
        self.remove_action.set_tone(theme.DESTRUCTIVE_BASE if on
                                    else theme.ACCENT_BASE)
        self._layout()
        self.update()

    def _on_chosen(self, media_id: str):
        # Travel closes the surface it travelled from.  Remove does not: the
        # whole point of a mode is that the second removal costs one press.
        self.closed.emit()
        self.title_chosen.emit(media_id)

    # ---------------------------------------------------------------- layout
    def panel_rect(self) -> QRectF:
        return QRectF((self.width() - theme.SEEALL_W) / 2.0,
                      (self.height() - theme.SEEALL_H) / 2.0,
                      theme.SEEALL_W, theme.SEEALL_H)

    def content_x(self) -> float:
        return self.panel_rect().left() + theme.SEEALL_PAD

    def head_y(self) -> float:
        return self.panel_rect().top() + theme.SEEALL_PAD

    def count_text(self) -> str:
        return "%d title%s" % (self._count, "" if self._count == 1 else "s")

    def count_rect(self) -> QRectF:
        """Where the count is drawn — paint and the spin's placement share it."""
        nx = self.content_x() + theme.RAIL_BULLET[0] + theme.SP_SM
        kx = nx + text_width(self._name, theme.T_SECTION) + theme.SP_L
        kw = text_width(self.count_text(), theme.T_MICRO)
        return QRectF(kx, self.head_y(), kw, theme.RAIL_HEAD_H)

    def spin_face_center(self) -> QPointF:
        """The spin diamond's drawn centre: ``SP_SM`` past the count, the same
        clearance the rule had there before, and on the head's own axis."""
        k = self.count_rect()
        return QPointF(k.right() + theme.SP_SM + theme.SEEALL_SPIN_D / 2.0,
                       k.center().y())

    def _layout(self):
        x = round(self.content_x())
        y = round(self.head_y())
        self.grid.move(x, y + theme.RAIL_HEAD_H + theme.RAIL_HEAD_GAP)
        if self._removable:
            c = self.spin_face_center()
            self.spin_button.move(round(c.x() - self.spin_button.width() / 2.0),
                                  round(c.y() - self.spin_button.height() / 2.0))
            # Above the grid: the 44 hit box reaches a few px past the head's
            # gap, and the diamond's lower point should win there, not a tile.
            self.spin_button.raise_()
        if self.remove_action.isVisible() or self._removable:
            self.remove_action.move(
                round(self.content_x() + theme.SEEALL_GRID_W
                      - self.remove_action.width()), y)

    def resizeEvent(self, event):
        self._layout()
        super().resizeEvent(event)

    # ----------------------------------------------------------------- paint
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(*theme.CONFIRM_SCRIM))
        r = self.panel_rect()
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.drawPolygon(panel(r))

        x = self.content_x()
        y = self.head_y()
        cy = y + theme.RAIL_HEAD_H / 2.0
        right = x + theme.SEEALL_GRID_W
        bw, bh = theme.RAIL_BULLET

        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.ACCENT_BASE))
        p.drawPolygon(triangle(x + bw / 2.0, cy, bw, bh, "right"))

        nx = x + bw + theme.SP_SM
        nw = text_width(self._name, theme.T_SECTION)
        draw_text(p, QRectF(nx, y, nw + 2, theme.RAIL_HEAD_H), self._name,
                  theme.T_SECTION, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter)

        # The count is a READOUT and takes Explore's own role for the same job.
        # It sits where the rail head's left action does, because the right end
        # is spent on REMOVE.
        kx = nx + nw + theme.SP_L
        label = self.count_text()
        kw = text_width(label, theme.T_MICRO)
        draw_text(p, QRectF(kx, y, kw + 2, theme.RAIL_HEAD_H), label,
                  theme.T_MICRO, theme.TEXT_SECONDARY,
                  Qt.AlignLeft | Qt.AlignVCenter)

        rule_a = kx + kw + theme.SP_SM
        if self._removable:
            rule_a = (self.spin_face_center().x() + theme.SEEALL_SPIN_D / 2.0
                      + theme.SP_SM)
        rule_b = right
        if self.remove_action.isVisible():
            rule_b = self.remove_action.x() - theme.SP_M
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
        if rule_b > rule_a:
            p.drawLine(QPointF(rule_a, cy), QPointF(rule_b, cy))
        p.end()

    def hideEvent(self, event):
        self.grid.stop_spin()
        super().hideEvent(event)

    # ------------------------------------------------------------- dismissal
    def keyPressEvent(self, event):
        """Escape costs one press more in the mode, and it is counted.

        Escape leaves remove mode; Escape again closes the popup; Escape again
        is the page's own.  That is Explore's rule — *dismiss, or leave if
        there is nothing to dismiss* — applied to a mode rather than a flyout.
        """
        if event.key() == Qt.Key_Escape:
            if self.grid.remove_mode():
                self.toggle_remove_mode()
            else:
                self.closed.emit()
            event.accept()
            return
        step = theme.SEEALL_ROW_PITCH
        if event.key() == Qt.Key_Down:
            self.grid.set_scroll(self.grid.scroll_value() + step)
        elif event.key() == Qt.Key_Up:
            self.grid.set_scroll(self.grid.scroll_value() - step)
        elif event.key() == Qt.Key_PageDown:
            self.grid.set_scroll(self.grid.scroll_value() + theme.SEEALL_VIEW_H)
        elif event.key() == Qt.Key_PageUp:
            self.grid.set_scroll(self.grid.scroll_value() - theme.SEEALL_VIEW_H)
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def mousePressEvent(self, event):
        # The scrim dismisses OUTRIGHT, from either mode: it is "get me out of
        # here" and it is far too large a target to hit by accident.  Escape is
        # the press that steps out of the mode.
        if not panel(self.panel_rect()).containsPoint(
                QPointF(event.position()), Qt.OddEvenFill):
            self.closed.emit()
            event.accept()
            return
        super().mousePressEvent(event)
