"""``ADD TITLE +`` — a bar, the Top 4 picker's field, and the shared panel.

``LAYOUT.md`` §9.12.  The app's **fifth** modal surface, and the smallest.

**Named for the list it writes, not for its gesture.**  ``WatchlistAddPopup``
and not ``AddTitlePopup``: this is ``WatchlistDiamond``'s own rule (§16.9),
where ``AddDiamondButton`` was renamed the day a second control did a related
job on a different surface.  The label in the rail head stays ``ADD TITLE +``,
because that is the user's word for the gesture and not the code's name for the
class.

**The field is the Top 4 picker's, exactly** — a ``SET_SEARCH_GLYPH`` 12
magnifier and a bare ``QLineEdit`` on an 18 px line, with no container of its
own and no underline of its own; the rule ``SP_SM`` below it is the underline,
and it goes accent under the field's width while the field is hot.  It drops
the same ``TitleSuggestionMenu`` both search bars drop, opens at
``SUGGEST_MIN_CHARS`` 1, lights row 0, and commits one ``media_id``.

**The popup is a BAR and the panel hangs below it.**  The first draft made this
a 520 × 499 surface with the panel inside, and two things killed that: a
``FlyoutMenu`` fills ``SURFACE_CONTROL`` and so does a modal panel, so the
panel would have been the same fill on the same fill separated by a hairline;
and 372 px of the surface would have been empty every time it opened.  Hung
below the bar, over the scrim, it behaves exactly as it does under Explore's
bar and the Top 4 field, and the empty state is a bar that says *type here*.

The bar's y is **fixed** so that bar + gap + panel centres as a group, which is
what stops the field moving under the cursor when the panel appears — the
property §8.11's two states protect one level down.

**One thing it cannot do, and it is not small.**  §8 says outright that a
watchlist holding a film the user has no copy of is *the ordinary case*, and
``Library.suggest_titles`` is the owned library and nothing else.  Catalogue
coverage is not a wider ``LIKE``: it is a ``title`` index or FTS5 in
``assemble.py``, a rebuild of an 18 GB file, the query moved off the GUI thread
and a debounce in front of it — a prefix query on the real file measured
3.01 s (§9.10).  Recorded here because a reader of this module will otherwise
assume it was an oversight.
"""

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import QLineEdit, QWidget

from . import theme
from .widgets import (TitleSuggestionMenu, draw_glyph, draw_text, font_for,
                      panel, text_width, triangle)


class WatchlistAddPopup(QWidget):
    """Scrim, one 520 × 117 bar, the field, and the panel it drops."""

    closed = Signal()
    add_requested = Signal(str)         # a media_id the window is to add
    query_changed = Signal(str)         # the page owns the library, not this

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self._count = 0

        self.edit = QLineEdit(self)
        self.edit.setFrame(False)
        self.edit.setFont(font_for(theme.T_BUTTON))
        self.edit.setTextMargins(0, 0, 0, 0)
        self.edit.setPlaceholderText("SEARCH TITLES")
        self.edit.setStyleSheet(
            "QLineEdit { background: transparent; border: none; color: %s; }"
            "QLineEdit::placeholder { color: %s; }"
            % (theme.TEXT_PRIMARY, theme.TEXT_TERTIARY)
        )
        self.edit.textChanged.connect(self.query_changed)
        self.edit.installEventFilter(self)

        self.menu = TitleSuggestionMenu(theme.ADD_CONTENT_W, self)
        self.menu.suggestion_chosen.connect(self._on_chosen)

        self.hide()

    # ------------------------------------------------------------------ data
    def open_on(self, count: int):
        self._count = int(count)
        self.edit.clear()
        self.menu.hide()
        self._layout()
        self.update()
        self.edit.setFocus()

    def set_count(self, count: int):
        """The head's readout, repainted from ``profile_changed`` coming back.

        **This is the feedback.**  Choosing does not close the popup — §9.9
        settled that shape: the panel closes, the typed text stays, and a
        second pick is one keystroke rather than a retype, which is the
        ordinary way anyone uses a watchlist.  So something has to say the add
        happened, and the count is the honest thing to say it with.  It is a
        readout of the file and never of the click: ``add_to_watchlist``
        refuses an id already on the list, and a locally incremented count
        would be wrong exactly then.
        """
        count = int(count)
        if count != self._count:
            self._count = count
            self.update()

    def count(self) -> int:
        return self._count

    def text(self) -> str:
        return self.edit.text()

    def set_items(self, items, logged=()):
        """Offer these, or close the panel.  The page decides what they are.

        ``logged`` is the ids that already carry a log entry, and the mark on
        those rows is the Log page's own — the third of the three pickers that
        were missing it (§19.6).  It defaults to empty because this popup is
        handed its rows by ``MainWindow`` and must keep working when built by
        hand with none.
        """
        items = tuple(items)
        if not items:
            self.menu.hide()
            return
        self.menu.set_items(items)
        logged = frozenset(logged or ())
        self.menu.set_markable(True)
        self.menu.set_marks({i.media_id for i in items
                             if i.media_id in logged})
        self.menu.move(round(self.content_x()),
                       round(self.bar_rect().bottom() + theme.SP_SM))
        self.menu.show()
        self.menu.raise_()

    def _on_chosen(self, media_id: str):
        self.menu.hide()
        self.add_requested.emit(media_id)

    # ---------------------------------------------------------------- layout
    def bar_rect(self) -> QRectF:
        """Fixed, and measured from the GROUP rather than from the bar.

        Centring the bar itself would put the panel's 372 px entirely below
        centre and make the whole thing bottom-heavy; centring the group and
        pinning the bar to its top means the field is in the same place before
        and after the panel opens.
        """
        top = round((self.height() - theme.ADD_GROUP_H) / 2.0)
        return QRectF((self.width() - theme.ADD_W) / 2.0, top,
                      theme.ADD_W, theme.ADD_BAR_H)

    def content_x(self) -> float:
        return self.bar_rect().left() + theme.ADD_PAD

    def head_y(self) -> float:
        return self.bar_rect().top() + theme.ADD_PAD

    def field_y(self) -> float:
        return self.head_y() + theme.RAIL_HEAD_H + theme.SP_L

    def rule_y(self) -> float:
        return self.field_y() + theme.SET_TITLE_H + theme.SP_SM

    def field_left(self) -> float:
        """Where the text starts — the glyph's width and its clearance."""
        return theme.SET_SEARCH_GLYPH + theme.SP_SM

    @property
    def hot(self) -> bool:
        return self.edit.hasFocus()

    def _layout(self):
        x = self.content_x() + self.field_left()
        self.edit.setGeometry(round(x), round(self.field_y()),
                              round(theme.ADD_CONTENT_W - self.field_left()),
                              theme.SET_TITLE_H)
        if self.menu.isVisible():
            self.menu.move(round(self.content_x()),
                           round(self.bar_rect().bottom() + theme.SP_SM))

    def resizeEvent(self, event):
        self._layout()
        super().resizeEvent(event)

    # ----------------------------------------------------------------- paint
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(*theme.CONFIRM_SCRIM))
        r = self.bar_rect()
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.drawPolygon(panel(r))

        x = self.content_x()
        y = self.head_y()
        cy = y + theme.RAIL_HEAD_H / 2.0
        right = x + theme.ADD_CONTENT_W
        bw, bh = theme.RAIL_BULLET

        # The same head the See All popup and the Watchlist rail carry: bullet,
        # name, rule, and a right-hand readout.  Three surfaces, one shape.
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.ACCENT_BASE))
        p.drawPolygon(triangle(x + bw / 2.0, cy, bw, bh, "right"))

        name = "Add to watchlist"
        nx = x + bw + theme.SP_SM
        nw = text_width(name, theme.T_SECTION)
        draw_text(p, QRectF(nx, y, nw + 2, theme.RAIL_HEAD_H), name,
                  theme.T_SECTION, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter)

        label = "%d title%s" % (self._count, "" if self._count == 1 else "s")
        kw = text_width(label, theme.T_MICRO)
        draw_text(p, QRectF(right - kw - 2, y, kw + 2, theme.RAIL_HEAD_H),
                  label, theme.T_MICRO, theme.TEXT_SECONDARY,
                  Qt.AlignRight | Qt.AlignVCenter)

        rule_a = nx + nw + theme.SP_SM
        rule_b = right - kw - theme.SP_M
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
        if rule_b > rule_a:
            p.drawLine(QPointF(rule_a, cy), QPointF(rule_b, cy))

        # The field's glyph, and then the one rule that is its underline.
        fcy = self.field_y() + theme.SET_TITLE_H / 2.0
        draw_glyph(p, "search", x + theme.SET_SEARCH_GLYPH / 2.0, fcy,
                   theme.SET_SEARCH_GLYPH,
                   QColor(theme.ACCENT_BASE if self.hot
                          else theme.TEXT_TERTIARY))
        ry = self.rule_y()
        p.setPen(QPen(QColor(theme.ACCENT_BASE) if self.hot
                      else QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
        p.drawLine(QPointF(x, ry), QPointF(right, ry))
        p.end()

    # ------------------------------------------------------------- dismissal
    def eventFilter(self, obj, event):
        if obj is not self.edit:
            return super().eventFilter(obj, event)
        if event.type() in (event.Type.FocusIn, event.Type.FocusOut):
            self.update()
        elif event.type() == event.Type.KeyPress:
            # Three presses, counted rather than assumed: the panel takes the
            # first, this surface the second, the page the third.
            # ``AccountNameField``'s convention is two and the Top 4 field's is
            # three; this is three.
            if self.menu.handle_key(event):
                return True
            if event.key() == Qt.Key_Escape:
                self.closed.emit()
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            if self.menu.isVisible():
                self.menu.hide()
            else:
                self.closed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        pos = QPointF(event.position())
        if panel(self.bar_rect()).containsPoint(pos, Qt.OddEvenFill):
            self.edit.setFocus()
            event.accept()
            return
        if self.menu.isVisible() and self.menu.geometry().contains(
                event.position().toPoint()):
            super().mousePressEvent(event)
            return
        self.closed.emit()
        event.accept()
