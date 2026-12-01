"""Window 7 — Reposition still.  Where in the picture the triangle looks.

Opened by the Top 4 slot menu (§11.2) on a slot that already has a still.  It
writes ``still_focus_x``, ``still_focus_y`` and ``still_zoom`` on that slot's
``MediaRef`` — the three source-image fractions §10.1 added — and nothing else.

**There is no Window 5** (§16.1) and 6 is Add screenshot, so this is 7.
A ``Qt.Window`` parented to ``SettingsWindow`` and closed by its
``closeEvent``, which is Window 6's arrangement exactly: a ``Qt.Window`` child
is not hidden with its parent, so without that it would outlive the window it
belongs to.

**Why the mode exists at all, in one number.**  ``TOP4_TRI_BASE`` 176 by
``TOP4_TRI_H`` 170 is an aspect of 1.035 — near square — and cover-fitting a
16∶9 frame into it keeps 1.035 ∕ 1.778 = **58 % of the width**.  Two fifths of
every still is cropped before anyone touches anything, and which two fifths is
not a decision the app can make.

**The triangle is fixed and the picture moves under it.**  The first design had
it the other way round — a triangular marquee sliding over a picture pinned to
the canvas — which was better while the marquee could not leave the frame,
because the constraint drew itself.  There is no constraint any more: §5
settled that the mode is *forgiving*, the picture may be pushed clean off, and
at ``STILL_ZOOM_MIN`` it is smaller than the triangle with black all round.  A
marquee model has nothing to say about either.

**Black where the picture is not**, and that is ``STILL_VOID`` — the app's one
pure black, a letterbox rather than a surface (``theme`` §8.14).  It is painted
first, across the whole triangle, and the picture over it, so no arithmetic
anywhere has to work out which part is uncovered.

**Four ways out, and they disagree on purpose.**  M2 and *Done* commit;
Escape and *Cancel* revert; the window's own close **commits**.  That last one
is ``AccountNameField``'s rule — *"Return commits, and so does clicking away"*
— and it is right here for the same reason: a framing is not a form, there is
nothing to submit and no way to be wrong, so the half-made one is worth
keeping.  M2 is what the user asked for; *Done* exists because a mode whose
only exit is an undiscoverable right-click strands anyone who does not read
the hint line, and it would be the app's only mouse-only exit.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from . import stills, theme
from .stills import StillView
from .widgets import HexButton, TextAction, draw_text, triangle


class RepositionStillWindow(QWidget):
    """Window 7.  ``set_target`` names the slot; ``framing_chosen`` answers.

    Carries the **media id** out, not the rank — Window 6's argument, and it
    matters more here: the menu behind this window still works, so the slot can
    be moved while the picture is being framed.
    """

    #: media_id, **the still this framing was aimed at**, focus_x, focus_y, zoom
    #:
    #: The path is in the payload because this window is not modal and neither
    #: is Window 6: the picker behind both stays live, so the slot's still can
    #: be REPLACED while a framing is being made on the old one.  Committing on
    #: the id alone then writes an aim computed on one frame onto a different
    #: one — and silently, because ``set_top_4_still`` had just cleared the aim
    #: for exactly that reason.  ``SettingsWindow`` compares before writing.
    framing_chosen = Signal(str, str, float, float, float)

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle(f"{theme.APP_NAME} — Reposition still")
        self.setStyleSheet(f"background: {theme.SURFACE_PAGE};")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)

        self._media_id = ""
        self._title = ""
        self._view = None           # the framing being edited
        self._opened_with = None    # what Escape puts back
        # Which way the drawn triangle points.  Rank 1 until told otherwise, so
        # the window is paintable before ``set_target`` has ever been called —
        # which is the state a re-presented window is in for one repaint.
        self._rank = 1
        self._down = 0.0, 0.0       # last drag position
        self._dragging = False
        self._committed = False

        self.done_button = HexButton("Done", None, theme.CONFIRM_BTN_W,
                                     theme.SHAPE_ACTION, self, accent=True)
        self.cancel_action = TextAction("Cancel", self)
        self.reset_action = TextAction("Reset", self)
        self.done_button.clicked.connect(self.commit)
        self.cancel_action.clicked.connect(self.revert)
        self.reset_action.clicked.connect(self.reset_framing)

        pad = theme.SET_PAD
        self._title_y = pad
        self._hint_y = self._title_y + theme.SET_TITLE_H + theme.SP_S
        self._canvas_y = self._hint_y + theme.T_MICRO.px + theme.SP_L
        self._actions_y = (self._canvas_y + theme.REPOS_CANVAS_H + theme.SP_XL)
        height = round(self._actions_y + theme.SHAPE_ACTION + pad)
        self.setFixedSize(theme.REPOS_W, height)

        self.done_button.move(pad, round(self._actions_y))
        self.cancel_action.move(
            pad + theme.CONFIRM_BTN_W + theme.SP_XL,
            round(self._actions_y
                  + (theme.SHAPE_ACTION - self.cancel_action.height()) / 2.0))
        self.reset_action.move(
            round(theme.REPOS_W - pad - self.reset_action.width()),
            round(self._actions_y
                  + (theme.SHAPE_ACTION - self.reset_action.height()) / 2.0))

    # ------------------------------------------------------------- contents
    def set_target(self, media_id: str, title: str, view: StillView, rank: int = 1):
        """Which slot, what to call it, the still and its current framing.

        ``rank`` only decides which way the drawn triangle points.  It is not
        stored and not carried out: the framing is against the triangle's
        BOUNDING BOX, so a slot moved from 1 to 2 keeps its aim and swaps which
        half of the box shows.  Storing it per-rank would mean re-framing after
        every Move, which is the worse of the two.
        """
        self._media_id = str(media_id or "")
        self._title = str(title or "") or self._media_id
        self._view = view.clamped() if view is not None else None
        self._opened_with = self._view
        self._rank = max(1, min(4, int(rank)))
        self._dragging = False
        self._committed = False
        self.update()

    def view(self):
        return self._view

    def media_id(self) -> str:
        return self._media_id

    # ------------------------------------------------------------- geometry
    def canvas_rect(self) -> QRectF:
        return QRectF(theme.SET_PAD, self._canvas_y,
                      theme.REPOS_CANVAS_W, theme.REPOS_CANVAS_H)

    def triangle_box(self) -> QRectF:
        """The bounding box the framing is computed against — the ONE source
        for the drawn triangle, the transform and the drag arithmetic."""
        c = self.canvas_rect()
        return QRectF(c.center().x() - theme.REPOS_TRI_BASE / 2.0,
                      c.center().y() - theme.REPOS_TRI_H / 2.0,
                      theme.REPOS_TRI_BASE, theme.REPOS_TRI_H)

    def triangle_shape(self):
        box = self.triangle_box()
        # Ranks 1 and 3 point down, 2 and 4 up — Top4Display's own alternation,
        # restated from the rank rather than stored, for the reason set_target
        # gives.
        return triangle(box.center().x(), box.center().y(),
                        theme.REPOS_TRI_BASE, theme.REPOS_TRI_H,
                        "down" if (self._rank - 1) % 2 == 0 else "up")

    # ---------------------------------------------------------------- verbs
    def reset_framing(self):
        """Centred, at cover fit.  The way out of any framing at all — which
        is what makes an unbounded pan safe rather than a trap."""
        if self._view is None:
            return
        self._view = StillView(self._view.path)
        self.update()

    def pan_by(self, dx: float, dy: float):
        """Move the picture by ``(dx, dy)`` **canvas pixels**.

        Converted to source fractions through the picture's drawn size, so a
        drag moves the picture exactly as far as the pointer went at every
        zoom — the thing that stops a zoomed-in framing feeling slippery.

        Nothing is clamped.  §5 settled the mode as forgiving; the recovery is
        ``Reset``, and a double-click is bound to it.
        """
        if self._view is None:
            return
        pix = stills.pixmap_for(self._view.path)
        if pix is None:
            return
        box = self.triangle_box()
        target = stills.target_rect_for(box, pix.width(), pix.height(),
                                        self._view)
        if target.width() <= 0 or target.height() <= 0:
            return
        self._view = StillView(self._view.path,
                               self._view.focus_x - dx / target.width(),
                               self._view.focus_y - dy / target.height(),
                               self._view.zoom)
        self.update()

    def zoom_by(self, factor: float):
        """Multiply the zoom, about the triangle's own centre.

        About the centre with no extra arithmetic, because the framing is
        defined as *this point of the source lands on the box's centre* — so
        the anchor is already the centre and changing the scale cannot move it.
        """
        if self._view is None:
            return
        self._view = StillView(self._view.path, self._view.focus_x,
                               self._view.focus_y,
                               stills.clamp_zoom(self._view.zoom * factor))
        self.update()

    def changed(self) -> bool:
        """Has the framing actually moved since the window opened?

        **A no-op visit must not write.**  Opening the mode and closing it
        without touching anything used to commit 0.5 / 0.5 / 1.0 onto a ref that
        had all three absent — which is a profile write, a ``profile_changed``
        storm that rebuilds both of Home's rails, and a ref that no longer
        round-trips byte for byte, all for looking at a picture.
        """
        if self._view is None or self._opened_with is None:
            return self._view is not self._opened_with
        return (self._view.focus_x, self._view.focus_y, self._view.zoom) != \
               (self._opened_with.focus_x, self._opened_with.focus_y,
                self._opened_with.zoom)

    def commit(self):
        if self._view is None or not self._media_id or not self.changed():
            self._committed = True
            self.close()
            return
        self._committed = True
        self.framing_chosen.emit(self._media_id, str(self._view.path),
                                 float(self._view.focus_x),
                                 float(self._view.focus_y),
                                 float(stills.clamp_zoom(self._view.zoom)))
        self.close()

    def revert(self):
        self._view = self._opened_with
        self._committed = True         # closing must not re-commit the revert
        self.close()

    # ---------------------------------------------------------------- mouse
    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            # M2 finishes the mode.  Free to use: §6 records that no QMenu
            # appears anywhere in this app, so right-click has no existing
            # meaning to collide with.
            self.commit()
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            self._dragging = True
            pos = event.position()
            self._down = pos.x(), pos.y()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._dragging:
            pos = event.position()
            self.pan_by(pos.x() - self._down[0], pos.y() - self._down[1])
            self._down = pos.x(), pos.y()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.reset_framing()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):
        notches = event.angleDelta().y() / 120.0
        if notches:
            self.zoom_by(theme.STILL_ZOOM_STEP ** notches)
        event.accept()

    def keyPressEvent(self, event):
        key = event.key()
        box = self.triangle_box()
        step = theme.REPOS_NUDGE
        if key == Qt.Key_Escape:
            self.revert()
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            self.commit()
        elif key == Qt.Key_Left:
            self.pan_by(box.width() * step, 0.0)
        elif key == Qt.Key_Right:
            self.pan_by(-box.width() * step, 0.0)
        elif key == Qt.Key_Up:
            self.pan_by(0.0, box.height() * step)
        elif key == Qt.Key_Down:
            self.pan_by(0.0, -box.height() * step)
        elif key in (Qt.Key_Plus, Qt.Key_Equal):
            self.zoom_by(theme.STILL_ZOOM_STEP)
        elif key == Qt.Key_Minus:
            self.zoom_by(1.0 / theme.STILL_ZOOM_STEP)
        elif key == Qt.Key_0:
            self.reset_framing()
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    # --------------------------------------------------------------- window
    def present(self):
        self.show()
        self.setWindowState(
            self.windowState() & ~Qt.WindowMinimized | Qt.WindowActive)
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def closeEvent(self, event):
        # Closing the window commits — AccountNameField's rule, and the reason
        # is the same: a framing is not a form.  ``revert`` and ``commit`` both
        # set the flag first, so this only fires for the OS close button.
        if not self._committed:
            self.commit()
        super().closeEvent(event)

    # -------------------------------------------------------------- drawing
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        pad = theme.SET_PAD
        w = self.width() - 2 * pad

        draw_text(p, QRectF(pad, self._title_y, w, theme.SET_TITLE_H),
                  self._title, theme.T_TILE_TITLE, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        # A mode with unusual verbs has to name them.  T_MICRO secondary is the
        # status line's idiom, one window over.
        draw_text(p, QRectF(pad, self._hint_y, w, theme.T_MICRO.px),
                  "Drag to move · Scroll to zoom · Right-click when done",
                  theme.T_MICRO, theme.TEXT_SECONDARY, elide=True)

        self._paint_canvas(p)
        p.end()

    def _paint_canvas(self, p: QPainter):
        canvas = self.canvas_rect()
        box = self.triangle_box()
        shape = self.triangle_shape()

        p.fillRect(canvas, QColor(theme.SURFACE_CONTROL))
        pix = stills.pixmap_for(self._view.path) if self._view else None
        if pix is None:
            p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(shape)
            draw_text(p, canvas, "No still to reposition", theme.T_MICRO,
                      theme.TEXT_TERTIARY, Qt.AlignCenter)
            return

        target = stills.target_rect_for(box, pix.width(), pix.height(),
                                        self._view)
        source = QRectF(0, 0, pix.width(), pix.height())

        # Outside the triangle, dimmed: this is what you are panning INTO, and
        # a framing decision made without seeing it is a guess.  Opacity rather
        # than a colour, so it works over any picture.
        p.save()
        p.setClipRect(canvas)
        p.setOpacity(theme.REPOS_DIM)
        p.drawPixmap(target, pix, source)
        p.restore()

        # Inside it, full strength over STILL_VOID.  Black first and across the
        # whole shape, so wherever the picture does not reach it stays black —
        # no arithmetic about which part is uncovered.
        path = QPainterPath()
        path.addPolygon(shape)
        path.closeSubpath()
        p.save()
        p.setClipPath(path)
        p.fillRect(path.boundingRect(), QColor(theme.STILL_VOID))
        p.drawPixmap(target, pix, source)
        p.restore()

        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.BORDER_W))
        p.drawPolygon(shape)
        # The canvas keeps a hairline of its own or the dimmed picture would
        # bleed to an edge the eye cannot find.
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
        p.drawRect(canvas)
