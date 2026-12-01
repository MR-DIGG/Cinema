"""The surface behind More… — every word the household can say about a title.

``LAYOUT.md`` §9.7.  The Modify menu in the highlight band holds four rows
because the band is 220 tall and that is all that fits; this is where the rest
of the vocabulary lives, where a new tag is named, and — the part that is not a
convenience — **where a claim can be taken back.**

That last one is why this ships in the same pass as the mark rather than after
it.  Marking a title *Adult* with Hide → Adult set makes it leave the page
under the cursor, which is the behaviour the user asked for and the receipt
that the claim reached the query.  The cost is that a mis-tick is invisible the
instant it happens, so the app has to have somewhere that lists what has been
said.  This is that place.

The second modal surface's second instance: same 520, same 26 of padding, same
scrim, same dismissal pair as ``LogEntryPopup`` (§6 — no OS-drawn surface
appears anywhere in this program).  A different width here would be a second
answer to a question §8.11 already settled.

**It writes nothing.**  Like the band, it asks: every row press leaves as a
signal, ``MainWindow`` writes, and the list repaints when ``tags_changed``
comes back.  §10.4, and the same trap the watchlist diamond had to avoid.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QPointF, QRectF, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import QLineEdit, QWidget

from . import theme, user_tags
from .widgets import (HexButton, diamond, draw_text, font_for, paint_row,
                      panel, text_width)

#: The list's one row that is not a tag.  Same guarantee ``MORE_KEY`` has:
#: ``slug()`` can never produce it, so it cannot collide with a typed name.
CREATE_KEY = "+create"


class ModifyPopup(QWidget):
    """Scrim, one 520 × 414 panel, and a list that is a vocabulary."""

    closed = Signal()
    #: The same shape the band emits, so ``MainWindow`` has one writer and not
    #: two: media id, tag, and what it should become.
    tag_toggled = Signal(str, str, bool)
    #: A label the user typed that is not in the vocabulary yet.  Creating and
    #: applying are one gesture — nobody names a tag in order not to use it.
    tag_created = Signal(str, str)          # media_id, label
    #: What was typed.  The popup holds the query and ``MainWindow`` holds the
    #: vocabulary that answers it — the same split every other surface uses,
    #: and the reason this widget can be shown with no tag file at all.
    query_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self._media_id = ""
        self._title = ""
        self._rows = []                     # (key, label, count, claim)
        self._hover = -1
        self._scroll = 0
        self._claim_count = 0
        self.setMouseTracking(True)

        self.field = QLineEdit(self)
        self.field.setFrame(False)
        self.field.setFont(font_for(theme.T_BODY))
        self.field.setPlaceholderText("Filter, or name a new tag")
        self.field.setTextMargins(0, 0, 0, 0)
        # Text over a hairline and never a box: §4 spends the design's one
        # rectangle on the tile thumbnail, and the log popup's field and
        # ``AccountNameField`` both made this call already.  The rule under it
        # is painted by this widget so it can span the content width.
        self.field.setStyleSheet(
            "QLineEdit { background: transparent; border: none; color: %s;"
            " selection-background-color: %s; }"
            % (theme.TEXT_PRIMARY, theme.ACCENT_BASE))
        self.field.textChanged.connect(self._on_typed)
        self.field.returnPressed.connect(self._on_return)

        self.dismiss = HexButton("Done", None, theme.MOD_POPUP_BTN_W,
                                 theme.SHAPE_ACTION, self)
        # Plain and never accent: **nothing in this surface commits.**  Every
        # tick has already been written by the time it is drawn, so the button
        # is a dismissal — ``CLOSE``'s own argument in §8.11.
        self.dismiss.clicked.connect(self.closed)

    # ------------------------------------------------------------------- data
    def media_id(self) -> str:
        return self._media_id

    def rows(self) -> list:
        return list(self._rows)

    def open_on(self, media_id: str, title: str, rows, claim_count: int = 0):
        self._media_id = media_id
        self._title = title or media_id
        self.field.clear()
        self.set_rows(rows, claim_count)

    def set_rows(self, rows, claim_count: int = 0):
        """Repaint from the file.  Called when ``tags_changed`` comes back."""
        self._rows = list(rows)
        self._claim_count = int(claim_count)
        self._scroll = max(0, min(self._scroll, self.max_scroll()))
        self.update()

    def query(self) -> str:
        return self.field.text()

    # ----------------------------------------------------------------- layout
    def panel_rect(self) -> QRectF:
        return QRectF((self.width() - theme.MOD_POPUP_W) / 2.0,
                      (self.height() - theme.MOD_POPUP_H) / 2.0,
                      theme.MOD_POPUP_W, theme.MOD_POPUP_H)

    def field_rect(self) -> QRectF:
        r = self.panel_rect()
        return QRectF(r.left() + theme.MOD_POPUP_PAD,
                      r.top() + theme.MOD_POPUP_PAD + theme.MOD_POPUP_HEAD
                      + theme.SP_L,
                      theme.MOD_POPUP_CONTENT_W, theme.MOD_POPUP_FIELD)

    def list_rect(self) -> QRectF:
        f = self.field_rect()
        return QRectF(f.left(), f.bottom() + theme.SP_M,
                      theme.MOD_POPUP_CONTENT_W, theme.MOD_POPUP_LIST_H)

    def max_scroll(self) -> int:
        return max(0, len(self._rows) * theme.MENU_ROW_H
                   - theme.MOD_POPUP_LIST_H)

    def row_rect(self, i: int) -> QRectF:
        r = self.list_rect()
        return QRectF(r.left(), r.top() + i * theme.MENU_ROW_H - self._scroll,
                      r.width(), theme.MENU_ROW_H)

    def row_index_at(self, pos) -> int:
        r = self.list_rect()
        if not r.contains(QPointF(pos)):
            return -1
        i = int((pos.y() - r.top() + self._scroll) // theme.MENU_ROW_H)
        return i if 0 <= i < len(self._rows) else -1

    def _layout_panel(self):
        f = self.field_rect()
        self.field.setGeometry(round(f.left()), round(f.top()),
                               round(f.width()),
                               round(f.height() - theme.SP_HAIR - theme.RULE_W))
        r = self.panel_rect()
        self.dismiss.move(
            round(r.right() - theme.MOD_POPUP_PAD - theme.MOD_POPUP_BTN_W),
            round(r.bottom() - theme.MOD_POPUP_PAD - theme.SHAPE_ACTION))

    def resizeEvent(self, event):
        self._layout_panel()
        super().resizeEvent(event)

    # ------------------------------------------------------------------ input
    def _on_typed(self, _text=""):
        self._scroll = 0
        self.query_changed.emit(self.query())

    def _on_return(self):
        if not self._rows:
            return
        self._press_row(0)

    def _press_row(self, i: int):
        key, label, _count, claim = self._rows[i]
        if key == CREATE_KEY:
            self.tag_created.emit(self._media_id, self.field.text().strip())
            self.field.clear()
            return
        self.tag_toggled.emit(self._media_id, key, claim != 1)

    def mousePressEvent(self, event):
        i = self.row_index_at(event.position())
        if i >= 0:
            self._press_row(i)
            event.accept()
            return
        # The scrim dismisses; the panel itself does not.
        if not panel(self.panel_rect()).containsPoint(
                QPointF(event.position()), Qt.OddEvenFill):
            self.closed.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        i = self.row_index_at(event.position())
        if i != self._hover:
            self._hover = i
            self.update()

    def leaveEvent(self, event):
        self._hover = -1
        self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event):
        if self.max_scroll():
            self._scroll = max(0, min(self.max_scroll(),
                                      self._scroll
                                      - event.angleDelta().y()))
            self.update()
        event.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.closed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ paint
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(*theme.CONFIRM_SCRIM))
        r = self.panel_rect()
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.drawPolygon(panel(r))

        # The head names the title, because a claim is about one film and a
        # popup that did not say which would be a list of words.
        head = QRectF(r.left() + theme.MOD_POPUP_PAD,
                      r.top() + theme.MOD_POPUP_PAD,
                      theme.MOD_POPUP_CONTENT_W, theme.MOD_POPUP_HEAD)
        tail = ("%d claims" % self._claim_count if self._claim_count != 1
                else "1 claim")
        tail_w = text_width(tail, theme.T_MICRO) + theme.SP_M
        draw_text(p, QRectF(head.left(), head.top(),
                            head.width() - tail_w, head.height()),
                  self._title, theme.T_SECTION, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        draw_text(p, head, tail, theme.T_MICRO, theme.TEXT_TERTIARY,
                  Qt.AlignRight | Qt.AlignVCenter)

        f = self.field_rect()
        p.fillRect(QRectF(f.left(), f.bottom() - theme.RULE_W,
                          f.width(), theme.RULE_W),
                   QColor(theme.ACCENT_BASE) if self.field.hasFocus()
                   else QColor(*theme.LINE_CONTROL_RGBA))

        p.save()
        p.setClipRect(self.list_rect())
        for i, (key, label, count, claim) in enumerate(self._rows):
            box = self.row_rect(i)
            if box.bottom() < self.list_rect().top() \
                    or box.top() > self.list_rect().bottom():
                continue
            lit = (i == self._hover)
            paint_row(p, box, "", lit)
            mark = QRectF(box.left(), box.center().y() - theme.MARK_SIZE / 2.0,
                          theme.MARK_SIZE, theme.MARK_SIZE)
            self._paint_claim(p, mark, claim)
            text_x = box.left() + theme.MARK_SIZE + theme.SP_SM
            right = ("new" if key == CREATE_KEY else str(count))
            right_w = text_width(right, theme.T_MICRO) + theme.SP_M
            draw_text(p, QRectF(text_x, box.top(),
                                box.width() - (text_x - box.left()) - right_w,
                                box.height()),
                      label, theme.T_BODY,
                      theme.TEXT_PRIMARY if (lit or claim is not None)
                      else theme.TEXT_SECONDARY,
                      Qt.AlignLeft | Qt.AlignVCenter, elide=True)
            draw_text(p, box, right, theme.T_MICRO, theme.TEXT_TERTIARY,
                      Qt.AlignRight | Qt.AlignVCenter)
            if i:
                p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.RULE_W))
                p.drawLine(QPointF(box.left(), box.top()),
                           QPointF(box.right(), box.top()))
        p.restore()
        p.end()

    @staticmethod
    def _paint_claim(p: QPainter, box: QRectF, claim):
        """Three states, and the third is the one most systems cannot show.

        Nothing said · said yes · **said no**.  A negative claim is the
        household contradicting the catalogue, and it has to be visible and
        reversible or the argument is one-sided.  It is drawn filled in
        ``TEXT_SECONDARY`` rather than accent: it is a claim, so it is filled,
        but it is not a *yes*, and accent in this app means one thing.
        """
        p.setBrush(Qt.NoBrush)
        if claim is None:
            p.setPen(QPen(QColor(theme.TEXT_SECONDARY), 1.2))
            p.drawPolygon(diamond(box, 0.6))
            return
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor(theme.ACCENT_BASE if claim == 1
                                 else theme.TEXT_SECONDARY)))
        p.drawPolygon(diamond(box))


def rows_for(tags, media_id: str, query: str) -> list:
    """The list, and the Create row when the typed name is not in it yet.

    A module function rather than a method on either side: it is the one place
    that joins a typed string to the vocabulary, and putting it here keeps
    ``UserTags`` free of the popup and the popup free of the file.
    """
    rows = list(tags.vocabulary(media_id, query))
    typed = user_tags.slug(query)
    if typed and typed not in {r[0] for r in rows} \
            and tags.definition(typed) is None:
        rows.insert(0, (CREATE_KEY, "Create “%s”" % query.strip(), 0, None))
    return rows
