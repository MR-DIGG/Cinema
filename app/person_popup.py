"""The person popup: one name, and every owned title behind it.

``LAYOUT.md`` §9.11.  What a credits row in the highlight band opens.

**A popup and not a page, which reverses §9.11's original plan.**  That plan
put a ``PersonPage`` at stack index 3, built out of ``TileRow``s.  Ian settled
it the other way on 2026-08-24, and the reasons hold up on their own:

- A page needs a stack slot, a back path and an empty state.  This needs none
  of them: it opens over whatever you were looking at and Escape puts you back
  exactly where you were, which is the whole of its navigation model.
- A page made of ``TileRow``s gets the highlight band inside it for free — and
  a band has a credits column, so the page could open a *second* person, and
  that one a third.  The popup cannot form that loop, because a grid is not a
  ``TileRow`` and does not open a band (``SeeAllPopup`` makes the same argument
  for the same reason).
- Stack index 3 stays unclaimed, and so does §9.10's index 2.

**It is the app's fifth modal surface** — after ``ConfirmPanel``,
``LogEntryPopup``, ``ModifyPopup``, ``SeeAllPopup`` and ``WatchlistAddPopup``
— and is drawn the same way: §6 records that no OS-drawn surface appears
anywhere in this program, so a ``QDialog`` here would be the first.

**It reuses ``TileGrid`` outright.**  What See all does is unroll a list of
titles into a seven-across grid that scrolls; that is exactly this, with a
different head.  A second grid would be a second place for the tile pitch, the
cut-row cue and the wheel step to drift apart.

**It reads and writes nothing.**  ``MainWindow`` hands it what ``Library.person``
answered; a click emits ``title_chosen`` and the window acts, the same path
``SeeAllPopup`` takes.
"""

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import theme
from .see_all_popup import TileGrid
from .widgets import draw_text, panel, text_width, triangle


class PersonPopup(QWidget):
    """The scrim, one ``panel()``, a two-line head and a grid.

    The head is the rail head's shape again — bullet, name, rule — with the
    person's roles set under the name in ``T_MICRO``.  Two lines rather than
    one because a name alone does not say *why* you are looking at this person,
    and `DIRECTOR · WRITER` is the answer in four words.
    """

    closed = Signal()
    title_chosen = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self._name = ""
        self._roles = ()
        self._count = 0

        self.grid = TileGrid(self)
        self.grid.title_chosen.connect(self._on_chosen)
        self.hide()

    # ------------------------------------------------------------------ data
    def open_on(self, name: str, roles=(), items=(), picture_views=None):
        self._name = str(name or "")
        self._roles = tuple(roles or ())
        self.set_items(items, picture_views)
        self.grid.set_scroll(0)

    def set_items(self, items, picture_views=None):
        items = tuple(items)
        self._count = len(items)
        self.grid.set_items(items)
        # Same breath as the tiles, for ``SeeAllPopup.set_items``'s reason.
        self.grid.set_pictures(picture_views)
        # The viewport is re-sized AFTER the tiles exist, because its height is
        # a function of how many there are.
        self.grid.setFixedSize(theme.PERSON_GRID_W, self.view_height())
        self.grid.set_scroll(self.grid.scroll_value())
        self._layout()
        self.update()

    def name(self) -> str:
        return self._name

    def roles(self) -> tuple:
        return self._roles

    def count(self) -> int:
        return self._count

    def role_text(self) -> str:
        """``DIRECTOR · WRITER``.  Uppercased at paint time by ``T_MICRO``.

        Every role the person holds **across the titles you own**, in the order
        they were met, which is the library's own sort order — so the role of
        their best-known owned film leads.  A person with no role recorded says
        nothing rather than an empty separator.
        """
        return " · ".join(r.replace("_", " ") for r in self._roles if r)

    def count_text(self) -> str:
        return "%d title%s" % (self._count, "" if self._count == 1 else "s")

    def _on_chosen(self, media_id: str):
        # Travel closes the surface it travelled from — ``SeeAllPopup``'s rule,
        # and the reason this cannot become a browsing loop.
        self.closed.emit()
        self.title_chosen.emit(media_id)

    # ---------------------------------------------------------------- layout
    #
    # **The panel fits its content, up to a ceiling.**  See all is a fixed
    # 676 because a watchlist is as long as the user made it; a person is
    # usually one or two owned titles, and a fixed panel would be four fifths
    # empty in the common case.  So the grid is as many rows as there are, and
    # ``PERSON_ROWS`` is the point at which it stops growing and starts
    # scrolling — where the cut row reappears as the cue that it does.
    #
    # A person with ONE owned title therefore gets a small panel holding one
    # tile.  That is the right answer and §9.11 is explicit that it must not be
    # special-cased into a message.

    def view_height(self) -> int:
        rows = max(1, (self._count + theme.PERSON_COLS - 1)
                   // theme.PERSON_COLS)
        if rows >= theme.PERSON_ROWS:
            return theme.PERSON_VIEW_H          # full, and the peek is the cue
        return rows * theme.PERSON_ROW_PITCH

    def panel_height(self) -> int:
        return (2 * theme.PERSON_PAD + theme.PERSON_HEAD_H
                + theme.RAIL_HEAD_GAP + self.view_height())

    def panel_rect(self) -> QRectF:
        h = self.panel_height()
        return QRectF((self.width() - theme.PERSON_W) / 2.0,
                      (self.height() - h) / 2.0, theme.PERSON_W, h)

    def content_x(self) -> float:
        return self.panel_rect().left() + theme.PERSON_PAD

    def head_y(self) -> float:
        return self.panel_rect().top() + theme.PERSON_PAD

    def _layout(self):
        self.grid.move(round(self.content_x()),
                       round(self.head_y() + theme.PERSON_HEAD_H
                             + theme.RAIL_HEAD_GAP))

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
        right = x + theme.PERSON_GRID_W
        cy = y + theme.RAIL_HEAD_H / 2.0
        bw, bh = theme.RAIL_BULLET

        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.ACCENT_BASE))
        p.drawPolygon(triangle(x + bw / 2.0, cy, bw, bh, "right"))

        # The name is `T_SECTION`, the rail head's own role — this IS a rail
        # head, and a person's name in a section's caps is the same object a
        # genre name is.
        name_x = x + bw + theme.SP_SM
        name_w = text_width(self._name, theme.T_SECTION)
        draw_text(p, QRectF(name_x, y, name_w + 2, theme.RAIL_HEAD_H),
                  self._name, theme.T_SECTION, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter)

        # The count sits where the rail head's left action does, so the two
        # heads carry their secondary fact in the same place.
        count = self.count_text()
        count_w = text_width(count, theme.T_MICRO)
        rule_a = name_x + name_w + theme.SP_M
        draw_text(p, QRectF(rule_a, y, count_w + 2, theme.RAIL_HEAD_H),
                  count, theme.T_MICRO, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignVCenter)
        rule_a += count_w + theme.SP_M
        if rule_a < right:
            p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.BORDER_W))
            p.drawLine(QRectF(rule_a, cy, right - rule_a, 0).topLeft(),
                       QRectF(rule_a, cy, right - rule_a, 0).topRight())

        roles = self.role_text()
        if roles:
            draw_text(p, QRectF(name_x, y + theme.RAIL_HEAD_H,
                                theme.PERSON_GRID_W, theme.T_MICRO.px + 2),
                      roles, theme.T_MICRO, theme.TEXT_TERTIARY,
                      Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        p.end()

    # ---------------------------------------------------------------- input
    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.closed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        # The scrim dismisses; the panel does not.  Same rule as every other
        # modal surface here.
        if not self.panel_rect().contains(event.position()):
            self.closed.emit()
            event.accept()
            return
        super().mousePressEvent(event)
