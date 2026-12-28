"""The Log page — a ruled ledger of three thousand entries, painted not built.

``LAYOUT.md`` §17.4–§17.10.  Build item 23, over item 22's ``user_log.db``.

**This is the first screen in the app that cannot dodge virtualisation.**
Explore samples ``RAIL_SAMPLE`` 20 titles per rail and calls it a rail; a
*sample of a ledger is not a ledger*, so the trick that carried every previous
page is unavailable here.  ``ResultsView`` cannot help either — it clips a
**moved child**, and three thousand rows at ``LOG_ROW_H`` 44 is 132,000 px of
geometry that must never exist as a widget.  So ``LedgerView`` is **one
QWidget** holding two integers and a list, and ``paintEvent`` draws exactly the
sixteen rows in view.  Twenty widgets at three thousand entries; twenty at
three hundred thousand.  Flat in N.

**What that costs, stated rather than discovered.**  No per-row Qt focus and no
per-row tab stop — the list is one tab stop, and arrow traversal, PgUp/PgDn,
Home/End and type-ahead are hand-written below.  No OS text selection in the
WRITING preview: to copy your own prose you open the row.  No native tooltips
or context menus.  Hit-testing is arithmetic, so the row "buttons" are a
fiction this paint code has to maintain consistently.  And a screen reader gets
one accessible object where a ``QListView`` would have exposed three thousand.
That last one is the real bill and there is no way to pay it and still have a
page that survives a wheel flick.

**The join happens here, in Python, once per query change.**  ``UserLog`` holds
the whole log in memory and ``Library`` opens ``matched_data.db`` per call and
deliberately holds no connection (Match ``os.replace``s it).  So a rebuild is
one dictionary lookup per entry against one batched library read — and doing
the cross-file join in Python rather than in SQL is also what stops a Year or
Kind filter becoming a four-thousand-element ``IN (…)`` list.

**Two axes, and they must not blur.**  The rating is a *run* — one shape,
varying fill, so the column reads down the page as a histogram.  Enjoyment is
the *nod* — ``log_entry_popup._nod()``, the same mark ``EntryEnjoymentSegment``
draws, so one field has one spelling (§16).  Sorting by one makes the other go
ragged, and the raggedness **is** the disagreement between head and gut.

**The editor is a state a row is put into**, not a region competing with the
list, and it opens **recorded**: every value legible, none of them pressable,
with one ``EditDiamondButton`` in the slot the first chevron will occupy.  On a
page whose primary act is scrolling three thousand rows, a band whose rating
can be nudged by a stray wheel is a hazard, and what it would damage is a file
nothing can rebuild.  The gate is protection, not ceremony — there is still no
Save.

**Three things here are deliberately not what §17 first specified**, and each
is recorded where it happens: ``LogSearchBar`` is not Explore's ``SearchBar``,
the Filter flyout drills down rather than cascading, and the divider and the
band wash sit at numbers ``theme.py``'s asserts corrected.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QPainter, QPainterPath, QPen,
                           QPixmap, QPolygonF)
from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QWidget

from . import theme, wash
from .explore_page import SourceToggle
from .library import decade_label, wash_index_for
from .log_entry_popup import EditDiamondButton, EntryRating, _nod
from .profile import MediaRef
from .widgets import (FacetButton, FlyoutMenu, HexButton, HomeButton,
                      IconDiamondButton, TextAction, TitleSuggestionMenu,
                      diamond, draw_text, font_for, hexagon, panel,
                      paint_row, shape_region, text_width, triangle)

#: The eight orders, and **row one is the default** — ``log_index`` descending,
#: which is the only sense of "newest" a file with no dates has (§17.1).
#:
#: ``enjoyment`` sits beside ``rating`` because §17.5 makes **both** columns
#: sortable and spends a paragraph on why: sorting by one makes the OTHER
#: column go ragged, and that raggedness is the disagreement between the two
#: axes, readable across fifteen rows in a single look.  It was reachable from
#: the column head (``LedgerView.SORT_COLS`` has always named it) before it was
#: reachable here, so pressing ENJOY set a sort that **no** ``_sort_key``
#: branch and **no** row in this tuple answered: the triangle moved to ENJOY,
#: the flyout's mark cleared because nothing matched it, and the rows came back
#: in log order.  A key has to exist in **all four** places or in none of
#: them: this tuple, ``_sort_key``, ``_bucket_label`` (or
#: ``LOG_ORDINAL_SORT_KEYS``) and — for the six that a head can also set —
#: ``LedgerView.SORT_COLS``.  ``smoke_test.py`` walks the tuple and checks the
#: first three of the four generically, so the next one cannot arrive half
#: wired the way ``enjoyment`` did.
#:
#: ``kind_manual_first`` is **not** named ``kind``: that word is the page's
#: choice of log, ``movie`` or ``tv``, and the two would read as one thing.
LOG_SORTS = (("recent", "Newest logged"), ("oldest", "Oldest logged"),
             ("rating", "Highest rated"), ("enjoyment", "Most enjoyed"),
             ("watched", "Most watched"),
             ("title", "Title A–Z"), ("year", "Year, newest"),
             ("kind_manual_first", "Manual first"))

#: Which of those seven order the ledger by ``log_index`` — the two whose spine
#: anchors are a **ruler** rather than a vocabulary of values.  ``recent`` is
#: ``_sort_key``'s fall-through and ``oldest`` is its first arm; both are read
#: by ``_rebuild_anchors``.  A third ordinal sort added to ``LOG_SORTS`` and
#: not to this tuple would take the semantic path and come back with no
#: anchors at all — the same class of two-places fact as ``SORT_COLS`` (§19.7).
LOG_ORDINAL_SORT_KEYS = ("recent", "oldest")

#: The Filter flyout's dimensions.  ``rewatched`` is one of them and not a
#: header hexagon: it was promoted to a button in a first draft and put back,
#: because a filter in two places is how a page starts lying about its state.
#: **Genre is not one of them, since 2026-08-24** — §19.7.  It is the only
#: dimension in this page's history that *went* rather than arrived, and the
#: reason is the column it filtered: a ledger cell has room for one genre and a
#: title has three, so the value it matched against was whichever sorted first
#: alphabetically.  A filter over an arbitrary field is a filter that is wrong
#: in a way nobody can see.  **Films / Series left on 2026-12-27**: films and
#: shows are separate logs, and the header's toggle chooses which one is open.
LOG_FILTERS = (("rewatched", "Rewatched"), ("rating", "Rating"),
               ("enjoyment", "Enjoyment"), ("year", "Year"))

_RATING_BANDS = (("any", "Any", None), ("5", "5.0", (10, 10)),
                 ("4", "4.0 – 4.5", (8, 9)), ("3", "3.0 – 3.5", (6, 7)),
                 ("2", "2.0 – 2.5", (4, 5)), ("1", "0.5 – 1.5", (1, 3)),
                 ("none", "Unrated", (0, 0)))
_ENJOY_ROWS = (("any", "Any"), ("3", "Loved"), ("2", "Enjoyed"),
               ("1", "Endured"), ("none", "Not said"))

#: The KIND column's own order, manual at the head.  A manual entry is the only
#: row on the page that names no file, which is what earns it the top: the
#: question it answers is *what have I logged that I do not own a copy of*, and
#: no filter reaches it.  ``.get`` with a rank past the end, so a kind this dict has never
#: heard of sorts last instead of raising inside a sort key.
_KIND_SORT_RANK = {"MANUAL": 0, "TV": 1, "FILM": 2}

#: What those three groups are called **in the spine's gutter**, which is 54 px
#: wide.  ``MANUAL`` sets 63.5 at ``T_MICRO`` and would be clipped by its own
#: label box; the gutter cannot widen, because its left edge is already 2 px
#: from the table's right (``LOG_TABLE_W`` is derived against exactly this).
#: So the one word that does not fit is abbreviated and the two that do are
#: left alone — the ENJOY ladder's precedent, written out rather than sliced,
#: because ``FILM[:3]`` is "FIL" and nothing is gained by shortening a word
#: that fits.  ``smoke_test.py`` measures all three against ``LOG_ANCHOR_W``.
_KIND_ANCHOR_LABEL = {"MANUAL": "MAN", "TV": "TV", "FILM": "FILM"}
_ENJOY_LABEL = {None: "Not said", 1: "Endured", 2: "Enjoyed", 3: "Loved"}

#: Eight hues exist in ``WASH_HUES``, so there are exactly **eight possible
#: chips in the app**.  Rendered once and blitted thereafter — the chip column
#: is otherwise the most expensive layer on a page that repaints on every wheel
#: notch.  Stated honestly: at eight buckets the chips are a coarse texture and
#: not an identifier.  They tell you when you have scrolled into a different
#: neighbourhood of the list; the title column tells you which film.
_CHIPS: dict = {}


def _chip(index: int) -> QPixmap:
    key = index % len(theme.WASH_HUES)
    pm = _CHIPS.get(key)
    if pm is None:
        d = theme.LOG_CHIP
        pm = QPixmap(d, d)
        pm.fill(QColor(0, 0, 0, 0))
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addPolygon(diamond(QRectF(0, 0, d, d)))
        p.setClipPath(path)
        wash.paint_wash(p, QRectF(0, 0, d, d), key)
        p.end()
        _CHIPS[key] = pm
    return pm


# ============================================================== the fifth shape

def pentagon(rect: QRectF, inset: float = 0.0) -> QPolygonF:
    """Point up, flat base.  **The one shape outside §4's family.**

    Added on the user's request 2026-08-24 and recorded rather than absorbed:
    it is the app's only control that *stays pressed*, so a shape nothing else
    uses marks a behaviour nothing else has.  A second pentagon anywhere is a
    regression, and that is why this lives here and not in ``widgets.py`` —
    §16.0's rule is that a page's own controls live with the page, and nothing
    else may reach for this by accident.
    """
    r = QRectF(rect).adjusted(inset, inset, -inset, -inset)
    x, y, w, h = r.x(), r.y(), r.width(), r.height()
    return QPolygonF([QPointF(x + w * 0.50, y),
                      QPointF(x + w, y + h * 0.38),
                      QPointF(x + w * 0.81, y + h),
                      QPointF(x + w * 0.19, y + h),
                      QPointF(x, y + h * 0.38)])


def _sheet(p: QPainter, cx: float, cy: float, ink: QColor) -> None:
    """A piece of paper — and it is **not a new glyph**.

    §4's ``panel`` is a rectangle with a corner cut, which is exactly what a
    sheet with a folded corner is, and ``SET_SHEET`` already puts one on screen
    at mark scale.  Drawn upright here because a document is taller than it is
    wide; the fold is the two strokes that make it read as paper rather than as
    a flyout.
    """
    w, h = theme.LOG_TOGGLE_SHEET
    c = theme.LOG_TOGGLE_CHAMFER
    x, y = cx - w / 2.0, cy - h / 2.0
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(ink, theme.BORDER_W, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
    p.drawPolygon(QPolygonF([
        QPointF(x, y), QPointF(x + w - c, y), QPointF(x + w, y + c),
        QPointF(x + w, y + h), QPointF(x, y + h)]))
    p.drawPolyline(QPolygonF([QPointF(x + w - c, y),
                              QPointF(x + w - c, y + c),
                              QPointF(x + w, y + c)]))


class WritingToggle(FacetButton):
    """The pentagon inside the search bar.  Off searches titles; on adds prose.

    **Named for what it reaches, not for where it sits.**  ``SearchScopeToggle``
    would describe half the app's search fields; this one belongs to one bar and
    turns on one column of one table.

    It is the only control in the program that stays pressed, which is why it
    is allowed to be the only shape outside the family — and why ``checked`` is
    real state here rather than the momentary ``isDown()`` every other
    ``FacetButton`` has.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(theme.LOG_TOGGLE_HIT, theme.LOG_TOGGLE_HIT)
        self.setToolTip("Search inside your writing")
        self.setAccessibleName("Search inside your writing")

    def _shape_rect(self) -> QRectF:
        d = theme.LOG_TOGGLE
        return QRectF((self.width() - d) / 2.0, (self.height() - d) / 2.0, d, d)

    def click_shapes(self):
        return (pentagon(self._shape_rect(), -theme.BORDER_W / 2),)

    def paint_body(self, p: QPainter):
        box = self._shape_rect()
        on = self.isChecked()
        if on:
            p.setPen(QPen(QColor(theme.TEXT_ON_ACCENT if self.hot
                                 else theme.ACCENT_BASE), theme.BORDER_W))
            p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
        else:
            p.setPen(self.surface_pen())
            p.setBrush(self.surface_brush())
        p.drawPolygon(pentagon(box, self.body_inset()))
        ink = QColor(theme.TEXT_ON_ACCENT) if on else self.ink()
        # Nudged down a little: a pentagon's centroid sits above its bounding
        # box's centre, so a glyph centred on the box reads high.
        _sheet(p, box.center().x(), box.center().y() + 1.5, ink)


class LogSearchBar(QWidget):
    """The bar, and the toggle living inside its right end.

    **Not ``explore_page.SearchBar``, and not a copy of it.**  Two divergences,
    both behavioural: this one *filters in place* where Explore's **commits and
    leaves**, and this one carries a control Explore's does not.  §9.9's ban on
    live narrowing is a ban with a reason — search there is a way *out* of the
    page to a different one — and here the results **are** the page, so the
    reason does not reach.  Two behaviours cannot share a widget, which is the
    same sentence Explore's own docstring uses to keep them apart.
    """

    query_changed = Signal(str)
    scope_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(theme.SEARCH_W, theme.SHAPE_NAV)
        self.edit = QLineEdit(self)
        self.edit.setFrame(False)
        self.edit.setFont(font_for(theme.T_BUTTON))
        self.edit.setStyleSheet(
            "QLineEdit { background: transparent; border: none; color: %s; }"
            "QLineEdit::placeholder { color: %s; }"
            % (theme.TEXT_PRIMARY, theme.TEXT_SECONDARY))
        x = theme.HEX_PAD_H + theme.HEX_GLYPH + theme.SP_SM
        right = theme.LOG_SEARCH_DIVIDER_X - theme.LOG_SEARCH_X - theme.SP_SM
        self.edit.setGeometry(round(x), round((theme.SHAPE_NAV - 24) / 2),
                              round(right - x), 24)
        self.edit.textChanged.connect(lambda t: self.query_changed.emit(t))
        self.edit.installEventFilter(self)

        self.toggle = WritingToggle(self)
        self.toggle.move(theme.LOG_TOGGLE_X - theme.LOG_SEARCH_X,
                         round((theme.SHAPE_NAV - theme.LOG_TOGGLE_HIT) / 2))
        self.toggle.toggled.connect(self._on_scope)
        self._sync_placeholder()

    def _on_scope(self, on: bool):
        self._sync_placeholder()
        self.scope_changed.emit(bool(on))

    def _sync_placeholder(self):
        # The placeholder says which of the two the bar is doing, so the state
        # is legible before anything is typed rather than only after.
        self.edit.setPlaceholderText(
            "SEARCH TITLES AND WRITING" if self.toggle.isChecked()
            else "SEARCH TITLES")

    def text(self) -> str:
        return self.edit.text().strip()

    def searches_writing(self) -> bool:
        return self.toggle.isChecked()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setMask(shape_region(self.rect(),
                                  (hexagon(QRectF(self.rect())),)))

    def eventFilter(self, obj, event):
        if obj is self.edit and event.type() in (event.Type.FocusIn,
                                                 event.Type.FocusOut):
            self.update()
        return super().eventFilter(obj, event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        box = QRectF(self.rect())
        lit = self.edit.hasFocus() or bool(self.edit.text())
        p.setPen(QPen(QColor(theme.ACCENT_BASE) if lit
                      else QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
        p.drawPolygon(hexagon(box, theme.HEX_NOTCH, theme.BORDER_W / 2))

        ink = QColor(theme.ACCENT_BASE if lit else theme.TEXT_SECONDARY)
        g = theme.HEX_GLYPH
        cx, cy = theme.HEX_PAD_H + g / 2.0, box.center().y()
        p.setPen(QPen(ink, theme.HOME_GLYPH_W))
        p.setBrush(Qt.NoBrush)
        r = g * 0.36
        p.drawEllipse(QPointF(cx - r * 0.28, cy - r * 0.28), r, r)
        p.drawLine(QPointF(cx + r * 0.32, cy + r * 0.32),
                   QPointF(cx + g / 2.0, cy + g / 2.0))
        # The divider is what makes the toggle read as part of the bar rather
        # than as something parked on top of it.
        x = theme.LOG_SEARCH_DIVIDER_X - theme.LOG_SEARCH_X
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
        p.drawLine(QPointF(x, box.top() + theme.SP_XS * 2),
                   QPointF(x, box.bottom() - theme.SP_XS * 2))
        p.end()


# ================================================================== one row

@dataclass(frozen=True)
class LedgerRow:
    """One line of the table — the log's fields plus the library's, joined.

    Frozen and flat on purpose: ``LedgerView`` paints these sixteen at a time
    inside a ``paintEvent``, so every value it needs has to be a lookup and
    never a call.
    """

    media_id: str
    log_index: int
    title: str
    year: int | None
    kind_text: str
    star_halves: int | None
    enjoyment: int | None
    watch_count: int
    note: str
    is_manual: bool
    wash_index: int = 0
    #: ``(field, start, end)`` for a search hit, or ``None``.  Computed at
    #: rebuild rather than at paint: the window around a match is a string
    #: operation and a paint event runs on every wheel notch.
    hit: tuple | None = None

    def sort_title(self) -> str:
        t = self.title.lower()
        for article in ("the ", "a ", "an "):
            if t.startswith(article):
                return t[len(article):]
        return t


# ============================================================== the ledger

class LedgerView(QWidget):
    """The table.  **One widget, two integers and a list.**

    ``_first`` and ``_offset`` are the scroll model in their entirety; nothing
    is ever moved.  ``paintEvent`` draws ``LOG_ROWS_VISIBLE`` rows from
    ``_first``, and the sixteenth clips at the frame — that clip is the scroll
    cue and must not be padded away (§9.11's rule, borrowed).

    Hit-testing is ``(y + offset) // LOG_ROW_H``, which means the row
    "buttons" are a fiction this class maintains.  Everything that would
    normally be a widget's own business — hover, keyboard focus, activation,
    type-ahead — is therefore explicit below, and if any of it disagrees with
    the paint code the user sees a row light up and a different one open.
    """

    row_activated = Signal(str)          # media_id
    sort_requested = Signal(str)         # a column key
    scrolled = Signal()

    #: Which column heads sort, in table order, and by which key.
    #:
    #: **These are column INDICES, and they are a second fact about a column
    #: that ``theme.py``'s width assert cannot see** (§19.7).  When GENRE was
    #: deleted at index 5 on 2026-08-24, rating/enjoyment/watched moved 6·7·8 →
    #: 5·6·7 — and had they not been moved, the sort triangle would have painted
    #: over the wrong head while a click on a head sorted by the wrong key,
    #: silently, with every geometry check still green.  Read by ``_paint_heads``
    #: **and** by the head hit-test in ``mouseReleaseEvent``, so both follow this
    #: dict; ``_paint_row``'s direct ``cols[n]`` reads do not, and are the third
    #: place to edit by hand.
    SORT_COLS = {0: "recent", 2: "title", 3: "year", 4: "kind_manual_first",
                 5: "rating", 6: "enjoyment", 7: "watched"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self._rows: tuple = ()
        self._first = 0
        self._offset = 0
        self._hover = -1
        self._lit = -1
        self._band_row = -1              # the row the entry band sits under
        self._band_h = 0
        self._type_ahead = ""
        self._type_clock = QTimer(self)
        self._type_clock.setSingleShot(True)
        self._type_clock.setInterval(900)
        self._type_clock.timeout.connect(self._clear_type_ahead)

    # ------------------------------------------------------------ the model
    def set_rows(self, rows):
        self._rows = tuple(rows)
        self._first = 0
        self._offset = 0
        self._hover = -1
        self._lit = -1 if not self._rows else min(self._lit, len(self._rows) - 1)
        self.update()
        self.scrolled.emit()

    def rows(self) -> tuple:
        return self._rows

    def lit_row(self) -> int:
        return self._lit

    def lit_media_id(self) -> str:
        if 0 <= self._lit < len(self._rows):
            return self._rows[self._lit].media_id
        return ""

    def set_lit_row(self, index: int):
        """Light a row from outside the view.

        Used by ``LogPage._apply`` when it re-anchors an open band after a
        rebuild.  Unlike the keyboard's ``_set_lit`` this deliberately does
        **not** reveal: the caller follows with its own
        ``reveal(index, LOG_BAND_SLOT)``, and two scrolls in a row fight —
        the second would undo the slot the band needs.
        """
        self._lit = max(-1, min(int(index), len(self._rows) - 1))
        self.update()

    def set_band(self, row: int, height: int):
        """Tell the paint code a band is open under ``row``.

        The band is a real widget inside a painted list, so this is the one
        place the two models touch — and the one place a scroll bug will show
        up first.  The view opens a hole of ``height`` and the page moves the
        widget into it on every scroll tick.
        """
        self._band_row = row
        self._band_h = max(0, int(height))
        self.update()

    def band_y(self) -> float:
        """Where the open band's top edge is, in this widget's coordinates."""
        if not self._band_h:
            return 0.0
        return self._hole_top() - self.scroll_value()

    # ----------------------------------------------------------- scrolling
    def total_height(self) -> float:
        return len(self._rows) * theme.LOG_ROW_H + self._band_h

    def scroll_max(self) -> float:
        """The end of the range, with ``LOG_LEDGER_TAIL_H`` of slack past the
        last row.  Without it the last row's bottom edge **is** the widget's,
        so the rule that closes the table fell one pixel outside and never
        drew.  The clipped row mid-scroll is untouched: that one is the cue."""
        return max(0.0, self.total_height() + theme.LOG_LEDGER_TAIL_H
                   - self.height())

    def scroll_value(self) -> float:
        return self._first * theme.LOG_ROW_H + self._offset

    def set_scroll(self, value: float):
        value = max(0.0, min(float(value), self.scroll_max()))
        self._first = int(value // theme.LOG_ROW_H)
        self._offset = int(value - self._first * theme.LOG_ROW_H)
        self.update()
        self.scrolled.emit()

    def scroll_fraction(self) -> float:
        top = self.scroll_max()
        return 0.0 if top <= 0 else self.scroll_value() / top

    def set_scroll_fraction(self, fraction: float):
        self.set_scroll(max(0.0, min(1.0, float(fraction))) * self.scroll_max())

    def wheelEvent(self, event):
        # Three rows a notch, and no faked momentum: the list is a ledger, and
        # a ledger that keeps moving after you stop is a ledger you overshoot.
        step = event.angleDelta().y() / 120.0
        if step:
            self.set_scroll(self.scroll_value() - step * 3 * theme.LOG_ROW_H)
            event.accept()

    def reveal(self, index: int, slot: int = None):
        """Bring ``index`` into view, optionally at a given viewport slot.

        Opening the band calls this with ``LOG_BAND_SLOT``: a row low on screen
        would otherwise put its band off the bottom.  **A row already at or
        above the slot does not move**, so clicking row two never makes the
        page jump under the cursor.
        """
        if not (0 <= index < len(self._rows)):
            return
        y = index * theme.LOG_ROW_H
        if slot is None:
            top = self.scroll_value()
            if y < top:
                self.set_scroll(y)
            elif y + theme.LOG_ROW_H > top + self.height():
                self.set_scroll(y + theme.LOG_ROW_H - self.height())
            return
        want = y - slot * theme.LOG_ROW_H
        if want > self.scroll_value():
            self.set_scroll(want)

    # ----------------------------------------------------------- geometry
    def _hole_top(self) -> float:
        """Where the band's hole begins, in content coordinates.

        ``_band_row`` **−1 means the hole is above row zero** — the create
        band, which has no row to hang under.  One helper for both the paint
        and the hit test, because the first version computed the hole twice
        with two different conditions and the create band ended up drawn over
        eight rows instead of above them.
        """
        return (self._band_row + 1) * theme.LOG_ROW_H

    def _row_y(self, index: int) -> float:
        y = index * theme.LOG_ROW_H - self.scroll_value()
        if self._band_h and index > self._band_row:
            y += self._band_h
        return y

    def row_at(self, y: float) -> int:
        """The ordinal under ``y``, or −1.  Arithmetic, not a widget lookup."""
        v = y + self.scroll_value()
        if self._band_h:
            top = self._hole_top()
            if v >= top + self._band_h:
                v -= self._band_h
            elif v >= top:
                return -1                       # inside the band's hole
        index = int(v // theme.LOG_ROW_H)
        return index if 0 <= index < len(self._rows) else -1

    # ------------------------------------------------------------- pointer
    def mouseMoveEvent(self, event):
        index = self.row_at(event.position().y())
        if index != self._hover:
            self._hover = index
            self.update()

    def leaveEvent(self, event):
        if self._hover != -1:
            self._hover = -1
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        index = self.row_at(event.position().y())
        if index < 0:
            return
        self._lit = index
        self.update()
        self.row_activated.emit(self._rows[index].media_id)

    # ------------------------------------------------------------ keyboard
    def _clear_type_ahead(self):
        self._type_ahead = ""

    def keyPressEvent(self, event):
        key = event.key()
        n = len(self._rows)
        if not n:
            return super().keyPressEvent(event)
        page = max(1, theme.LOG_ROWS_FULL)
        if key == Qt.Key_Down:
            self._move_lit(1)
        elif key == Qt.Key_Up:
            self._move_lit(-1)
        elif key == Qt.Key_PageDown:
            self._move_lit(page)
        elif key == Qt.Key_PageUp:
            self._move_lit(-page)
        elif key == Qt.Key_Home:
            self._set_lit(0)
        elif key == Qt.Key_End:
            self._set_lit(n - 1)
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            if self._lit >= 0:
                self.row_activated.emit(self._rows[self._lit].media_id)
        elif event.text() and event.text().isprintable() and event.text() != " ":
            # Type-ahead, because a three-thousand-row list with no way to jump
            # by name is a list you scroll past what you wanted.
            self._type_ahead += event.text().lower()
            self._type_clock.start()
            for i, row in enumerate(self._rows):
                if row.sort_title().startswith(self._type_ahead):
                    self._set_lit(i)
                    break
        else:
            return super().keyPressEvent(event)
        event.accept()

    def _set_lit(self, index: int):
        self._lit = max(0, min(int(index), len(self._rows) - 1))
        self.reveal(self._lit)
        self.update()

    def _move_lit(self, delta: int):
        self._set_lit((self._lit if self._lit >= 0 else 0) + delta)

    # -------------------------------------------------------------- painting
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        if not self._rows:
            p.end()
            return
        first = max(0, int((self.scroll_value()) // theme.LOG_ROW_H) - 1)
        last = min(len(self._rows), first + theme.LOG_ROWS_VISIBLE + 3)
        for i in range(first, last):
            y = self._row_y(i)
            if y > self.height() or y + theme.LOG_ROW_H < 0:
                continue
            self._paint_row(p, self._rows[i], i, y)
        p.end()

    def table_w(self) -> int:
        """The table this view is drawing — it is laid out from x 0 to the
        table's right edge, so its own width says how wide the page made it
        (``theme.log_table_w``).  Measured, not handed in, so a repaint can
        never use a width from before the last resize."""
        return max(theme.LOG_TABLE_W, self.width() - theme.LOG_TABLE_X)

    def _paint_row(self, p: QPainter, row: LedgerRow, index: int, y: float):
        table_w = self.table_w()
        cols = theme.log_cols(table_w)
        x0 = theme.LOG_TABLE_X
        box = QRectF(x0, y, table_w, theme.LOG_ROW_H)
        lit = index == self._lit
        if lit:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
            p.drawRect(box)
            p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
            p.drawRect(QRectF(x0, y, theme.ROW_MARK_W, theme.LOG_ROW_H))
        elif index == self._hover:
            paint_row(p, box, "", True)

        # 1 · the ordinal, right-aligned so the column reads as a column
        draw_text(p, QRectF(cols[0][0], y, cols[0][1] - theme.SP_M,
                            theme.LOG_ROW_H),
                  "#%d" % row.log_index, theme.T_TILE_META,
                  theme.ACCENT_BASE if lit else theme.TEXT_TERTIARY,
                  Qt.AlignRight | Qt.AlignVCenter)

        # 2 · the wash — hollow when nothing is attached
        cx = cols[1][0] + theme.LOG_CHIP_INSET
        cy = y + (theme.LOG_ROW_H - theme.LOG_CHIP) / 2.0
        chip = QRectF(cx, cy, theme.LOG_CHIP, theme.LOG_CHIP)
        if row.is_manual:
            p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.RULE_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(diamond(chip))
        else:
            p.drawPixmap(int(cx), int(cy), _chip(row.wash_index))

        # 3 · the title, with the search hit underlined where there is one
        self._paint_hit(p, QRectF(cols[2][0], y, cols[2][1] - theme.SP_M,
                                  theme.LOG_ROW_H),
                        row.title or row.media_id, theme.T_TILE_TITLE,
                        theme.TEXT_PRIMARY,
                        row.hit if row.hit and row.hit[0] == "title" else None)

        ter = theme.TEXT_TERTIARY
        draw_text(p, QRectF(cols[3][0], y, cols[3][1], theme.LOG_ROW_H),
                  str(row.year) if row.year else "", theme.T_TILE_META, ter)
        # KIND holds ``MANUAL`` outright now.  It used to borrow the GENRE cell
        # beside it — legal only because that cell is empty on exactly the rows
        # that print ``MANUAL`` — and the borrow was **executable**, not a
        # comment: deleting GENRE without deleting the merge would have merged
        # KIND into RATING (§19.7).  ``LOG_COL_KIND`` is 76 instead, which fits
        # the word with the page's own ``SP_M`` gutter after it.
        draw_text(p, QRectF(cols[4][0], y, cols[4][1] - theme.SP_M,
                            theme.LOG_ROW_H),
                  row.kind_text, theme.T_MICRO, ter)

        self._paint_rating(p, cols[5][0], y, row.star_halves)
        self._paint_enjoy(p, cols[6][0] + cols[6][1] / 2.0,
                          y + theme.LOG_ROW_H / 2.0, row.enjoyment)
        self._paint_seen(p, cols[7][0], y, row.watch_count)

        self._paint_hit(p, QRectF(cols[8][0], y, cols[8][1] - theme.SP_M,
                                  theme.LOG_ROW_H),
                        row.note, theme.T_TILE_META, theme.TEXT_SECONDARY,
                        row.hit if row.hit and row.hit[0] == "note" else None)

        # The quire rule — every fifth ordinal, not under every row.  An
        # accounting ledger's own device: it removes fourteen hairlines a
        # screen and gives the eye a five-row unit to keep its place by.  A
        # stripe was never available, because a stripe is a rectangle.
        #
        # The last row closes the table whatever its ordinal, and closes it in
        # ``LINE_CONTROL`` — the weight the head rule opens it with — because a
        # quire rule lands there only when the count happens to divide by five,
        # and a ledger that stops mid-quire against the frame reads as a list
        # still loading.  ``LOG_LEDGER_TAIL_H`` is what leaves it somewhere to
        # be drawn.
        closing = index == len(self._rows) - 1
        if closing or (index + 1) % theme.LOG_QUIRE == 0:
            p.setPen(QPen(QColor(*(theme.LINE_CONTROL_RGBA if closing
                                   else theme.LINE_TRACK_RGBA)), theme.RULE_W))
            p.drawLine(QPointF(x0, y + theme.LOG_ROW_H),
                       QPointF(x0 + table_w, y + theme.LOG_ROW_H))

    def _paint_hit(self, p, rect, text, role, colour, hit):
        if not hit:
            draw_text(p, rect, text, role, colour, elide=True)
            return
        _, start, end = hit
        head, mid = text[:start], text[start:end]
        wh = text_width(head, role)
        wm = text_width(mid, role)
        draw_text(p, rect, text, role, colour, elide=True)
        if wh + wm > rect.width():
            return
        # TextAction's own idiom, reused as a highlighter — the accent
        # underline is already what this app means by "this word is live".
        p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.UNDERLINE_W))
        base = rect.center().y() + role.px / 2.0 + 2
        p.drawLine(QPointF(rect.x() + wh, base), QPointF(rect.x() + wh + wm, base))

    def _paint_rating(self, p, x, y, halves):
        mark, pitch = theme.LOG_STAR
        cy = y + (theme.LOG_ROW_H - mark) / 2.0
        if not halves:
            # Absence, not an empty run: five hollow diamonds would read as
            # "nought out of five", and unrated is not a rating of nought.
            p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.RULE_W))
            p.drawLine(QPointF(x, y + theme.LOG_ROW_H / 2.0),
                       QPointF(x + theme.LOG_UNRATED_DASH,
                               y + theme.LOG_ROW_H / 2.0))
            return
        for i in range(5):
            box = QRectF(x + i * pitch, cy, mark, mark)
            got = halves - i * 2
            if got >= 2:
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
                p.drawPolygon(diamond(box))
            else:
                p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.RULE_W))
                p.setBrush(Qt.NoBrush)
                p.drawPolygon(diamond(box))
                if got == 1:
                    # Half a star is the diamond's own LEFT TRIANGLE — §4 has
                    # no star, and a diamond split down its axis is two
                    # triangles, so this is the family drawing itself.
                    p.setPen(Qt.NoPen)
                    p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
                    p.drawPolygon(QPolygonF([
                        QPointF(box.center().x(), box.top()),
                        QPointF(box.center().x(), box.bottom()),
                        QPointF(box.left(), box.center().y())]))

    def _paint_enjoy(self, p, cx, cy, score):
        if not score:
            # The segment's own shell, empty — what the control looks like with
            # nothing chosen, so the row shows its rest state rather than a
            # mark that would collide with the level nod.
            w, h = theme.LOGGED_HEX
            p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.RULE_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(hexagon(QRectF(cx - w / 2.0, cy - h / 2.0, w, h),
                                  theme.LOGGED_HEX_NOTCH))
            return
        _nod(p, cx, cy, theme.LOG_NOD_ROW, int(score),
             QColor(theme.TEXT_PRIMARY))

    def _paint_seen(self, p, x, y, count):
        if count < 2:
            return          # blank on most rows, so a rewatch is a mark in an
                            # empty lane rather than one number among three
        g = theme.LOG_SEEN_GLYPH
        cy = y + theme.LOG_ROW_H / 2.0
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor(theme.TEXT_TERTIARY)))
        p.drawPolygon(triangle(x + g * 0.30, cy, g * 0.55, g * 0.8, "left"))
        p.drawPolygon(triangle(x + g * 0.72, cy, g * 0.55, g * 0.8, "left"))
        draw_text(p, QRectF(x + g + theme.SP_XS, y, 30, theme.LOG_ROW_H),
                  str(count), theme.T_TILE_TITLE, theme.TEXT_PRIMARY)


# ============================================================== the spine

class ScrubSpine(QWidget):
    """The right margin, terminating in the Home button.

    A scrollbar was never available — a scrollbar is a rectangle — and a
    proportional thumb is arithmetic rather than taste: fifteen rows of three
    thousand is **2.6 px**.  So the marker is fixed-size and the anchors carry
    the meaning, and ``IconDiamondButton`` is not the answer either, because it
    pages by ``RAIL_PAGE`` 5 and three thousand rows is six hundred presses.

    Two lanes, two mappings, and they answer different questions: the axis says
    *where in the answer you are*, the history lane says *where in your whole
    logging history the answer falls*.  Because the file has no dates,
    ``log_index`` position is the only chronology there is — so "rated 4.5+"
    stops being a count and becomes a stipple.
    """

    scrubbed = Signal(float)             # 0..1
    anchor_clicked = Signal(int)         # a row ordinal

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFixedWidth(theme.LOG_SPINE_AXIS - theme.LOG_TABLE_X
                           - theme.LOG_TABLE_W + theme.LOG_SPINE_HIT)
        #: The axis as a PAGE x — the Home diamond's centre, which moves with
        #: the frame.  ``LogPage.resizeEvent`` keeps it current.
        self._axis_page_x = theme.LOG_SPINE_AXIS
        self._fraction = 0.0
        self._anchors: tuple = ()        # ((label, fraction, row), …)
        self._history: tuple = ()        # fractions 0..1 in the FULL range
        self._dragging = False
        self._hover_anchor = -1

    def set_fraction(self, value: float):
        value = max(0.0, min(1.0, float(value)))
        if abs(value - self._fraction) > 1e-6:
            self._fraction = value
            self.update()

    def set_anchors(self, anchors):
        self._anchors = tuple(anchors)
        self.update()

    def set_history(self, fractions):
        self._history = tuple(fractions)
        self.update()

    # ------------------------------------------------------------- geometry
    def _axis_x(self) -> float:
        """The axis, in **this widget's** coordinates.

        ``LOG_SPINE_AXIS`` is a page coordinate — the Home diamond's own centre
        — so it has to come back through ``self.x()`` exactly once.  A first
        version subtracted a second offset as well and painted the whole spine
        118 px off the right edge, invisibly.
        """
        return self._axis_page_x - self.x()

    def set_axis(self, page_x: int):
        if page_x != self._axis_page_x:
            self._axis_page_x = int(page_x)
            self.update()

    def _track(self) -> tuple:
        """The scrubbable span, **inset from the widget's own edges**.

        Everything this class draws is centred ON this span — the marker at the
        current fraction, an anchor's tick and its label — and a widget clips
        its own painting at its rect.  Edge to edge, that cost the bottom half
        of the marker at the end of the list and the top half of the first
        anchor's label at the start of it.  One helper, so the paint and
        ``_fraction_at`` cannot disagree about where 1.0 is.
        """
        inset = float(theme.LOG_SPINE_END_INSET)
        return inset, max(inset, float(self.height()) - inset)

    def track_span(self) -> float:
        """How long the track is in pixels — for the page, which has to know
        how far apart two fractions land before it drops one for crowding."""
        top, bottom = self._track()
        return max(1.0, bottom - top)

    def _y_for(self, fraction: float) -> float:
        top, bottom = self._track()
        return top + (bottom - top) * max(0.0, min(1.0, fraction))

    def _fraction_at(self, y: float) -> float:
        top, bottom = self._track()
        span = max(1.0, bottom - top)
        return max(0.0, min(1.0, (y - top) / span))

    # -------------------------------------------------------------- pointer
    def _anchor_at(self, pos) -> int:
        for i, (_label, fraction, _row) in enumerate(self._anchors):
            y = self._y_for(fraction)
            if abs(pos.y() - y) <= theme.LOG_ANCHOR_GAP / 2.0 and \
                    pos.x() < self.width() - theme.LOG_SPINE_HIT:
                return i
        return -1

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        index = self._anchor_at(event.position())
        if index >= 0:
            self.anchor_clicked.emit(self._anchors[index][2])
            return
        if event.position().x() >= self.width() - theme.LOG_SPINE_HIT:
            self._dragging = True
            self.scrubbed.emit(self._fraction_at(event.position().y()))

    def mouseMoveEvent(self, event):
        if self._dragging:
            self.scrubbed.emit(self._fraction_at(event.position().y()))
            return
        index = self._anchor_at(event.position())
        if index != self._hover_anchor:
            self._hover_anchor = index
            self.update()

    def mouseReleaseEvent(self, event):
        self._dragging = False

    def leaveEvent(self, event):
        self._hover_anchor = -1
        self.update()
        super().leaveEvent(event)

    def is_dragging(self) -> bool:
        return self._dragging

    # ------------------------------------------------------------- painting
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        top, bottom = self._track()
        ax = self._axis_x()
        track = QColor(*theme.LINE_TRACK_RGBA)

        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(track))
        p.drawRect(QRectF(ax - theme.PROGRESS_W / 2.0, top,
                          theme.PROGRESS_W, bottom - top))

        # The history lane — drawn only while something is filtered.  At rest
        # everything is retained, so there is nothing to show and a full-height
        # accent bar would be the loudest thing on a quiet page.
        if self._history:
            hx = ax - theme.LOG_SPINE_HISTORY_DX
            p.setBrush(QBrush(track))
            p.drawRect(QRectF(hx - 1, top, theme.PROGRESS_W, bottom - top))
            p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
            for fraction in self._history:
                p.drawRect(QRectF(hx - 1, self._y_for(fraction),
                                  theme.PROGRESS_W, 2))

        for i, (label, fraction, _row) in enumerate(self._anchors):
            y = self._y_for(fraction)
            lit = i == self._hover_anchor
            p.setPen(QPen(QColor(theme.ACCENT_BASE) if lit
                          else QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
            p.drawLine(QPointF(ax - theme.LOG_SPINE_TICK, y), QPointF(ax, y))
            draw_text(p, QRectF(ax - theme.LOG_SPINE_TICK - theme.SP_SM
                                - theme.LOG_ANCHOR_W, y - theme.LOG_ROW_H / 2.0,
                                theme.LOG_ANCHOR_W, theme.LOG_ROW_H),
                      label, theme.T_MICRO,
                      theme.TEXT_PRIMARY if lit else theme.TEXT_TERTIARY,
                      Qt.AlignRight | Qt.AlignVCenter)

        # RAIL_BULLET's shape doing PROGRESS_MARKER's job: a fixed-size mark,
        # because the proportional one would be under three pixels.
        w, h = theme.RAIL_BULLET
        my = self._y_for(self._fraction)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
        p.drawPolygon(QPolygonF([QPointF(ax, my), QPointF(ax + w, my - h / 2.0),
                                 QPointF(ax + w, my + h / 2.0)]))
        p.end()


# =========================================================== the entry band

class EntryBand(QWidget):
    """The editor — a state a row is put into, in four modes.

    ``RECORDED`` is what opening a row gives: every value legible and none of
    them pressable, with one ``EditDiamondButton`` sitting **in lane 1's
    left-chevron slot**, so pressing it turns one control into six exactly
    where the one was and the band neither moves nor changes size.  That is the
    property ``HIGHLIGHT_H`` protects one level up and the log popup's header
    protects one level down.

    ``CREATE`` and ``MANUAL`` carry a title line the other two do not, because
    there is no row above them to act as a title bar — which is the whole
    reason ``LOG_BAND_NEW_H`` is one row taller.  The line swaps text for text
    when a title lands, so the surface cannot shift under the cursor.
    """

    RECORDED, EDITING, CREATE, MANUAL = 0, 1, 2, 3

    committed = Signal()                 # something was written
    create_requested = Signal()          # the first mark or the first character
    closed = Signal()
    title_query = Signal(str)            # the create field, every keystroke
    attach_requested = Signal()
    delete_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mode = self.RECORDED
        self._log = None
        self._account = ""
        self._entry = None
        self._row = None
        self._next_index = 1
        self._created = False            # this band began life as a create
        #: The title the picker chose, held until the first mark or the first
        #: character makes a row of it.  Declared here rather than stapled on
        #: from outside: an attribute the page invents on another object is one
        #: nothing can find later, and the first version of this class had two.
        self.pending_media_id = ""
        self.pending_title = ""

        self.rating = EntryRating(self, mark=theme.LOG_RATING_MARK,
                                  gap=theme.SP_S)
        self.rating.star_halves_changed.connect(self._on_rating)

        self.clear_rating = TextAction("Clear rating", self)
        self.clear_rating.clicked.connect(self.rating.clear)

        self.enjoy_left = IconDiamondButton("left", self)
        self.enjoy_right = IconDiamondButton("right", self)
        self.enjoy_left.clicked.connect(lambda: self._step_enjoy(-1))
        self.enjoy_right.clicked.connect(lambda: self._step_enjoy(1))
        self.watch_left = IconDiamondButton("left", self)
        self.watch_right = IconDiamondButton("right", self)
        self.watch_left.clicked.connect(lambda: self._step_watch(-1))
        self.watch_right.clicked.connect(lambda: self._step_watch(1))
        self.rate_left = IconDiamondButton("left", self)
        self.rate_right = IconDiamondButton("right", self)
        self.rate_left.clicked.connect(lambda: self._step_rating(-1))
        self.rate_right.clicked.connect(lambda: self._step_rating(1))

        self.edit = EditDiamondButton(self)
        self.edit.clicked.connect(lambda: self.set_mode(self.EDITING))

        self.field = QPlainTextEdit(self)
        self.field.setFrameStyle(0)
        self.field.setFont(font_for(theme.T_BODY))
        self.field.document().setDocumentMargin(0)
        self.field.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.field.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.field.setStyleSheet(
            "QPlainTextEdit { background: transparent; border: none; color: %s;"
            " selection-background-color: %s; }"
            % (theme.TEXT_PRIMARY, theme.ACCENT_BASE))
        self.field.textChanged.connect(self._on_typed)
        self._prose_clock = QTimer(self)
        self._prose_clock.setSingleShot(True)
        self._prose_clock.setInterval(800)
        self._prose_clock.timeout.connect(self.commit_prose)

        self.title_field = QLineEdit(self)
        self.title_field.setFrame(False)
        self.title_field.setFont(font_for(theme.T_BODY))
        self.title_field.setStyleSheet(
            "QLineEdit { background: transparent; border: none; color: %s; }"
            "QLineEdit::placeholder { color: %s; }"
            % (theme.TEXT_PRIMARY, theme.TEXT_SECONDARY))
        self.title_field.setPlaceholderText("Find a title")
        self.title_field.textChanged.connect(
            lambda t: self.title_query.emit(t.strip()))
        self.title_field.textChanged.connect(lambda _t: self.sync_actions())
        self.year_field = QLineEdit(self)
        self.year_field.setFrame(False)
        self.year_field.setFont(font_for(theme.T_BODY))
        self.year_field.setStyleSheet(self.title_field.styleSheet())
        self.year_field.setPlaceholderText("Year")

        self.manual_action = TextAction("Manual entry", self)
        self.manual_action.clicked.connect(self._toggle_manual)
        self.attach_action = TextAction("Attach a title", self)
        self.attach_action.clicked.connect(self.attach_requested)
        self.delete_action = TextAction("Delete entry", self,
                                        tone=theme.DESTRUCTIVE_BASE)
        self.delete_action.clicked.connect(self.delete_requested)
        #: The create for an entry with nothing to say: a mark or a character
        #: makes the row by itself, and a title logged with neither has none.
        self.log_action = TextAction("Log it", self)
        self.log_action.clicked.connect(self._on_log_it)
        self._foot = ""

    # ------------------------------------------------------------- the model
    def set_log(self, log, account_id: str):
        self._log = log
        self._account = str(account_id)

    def mode(self) -> int:
        return self._mode

    def entry(self):
        return self._entry

    def open_on(self, entry, row):
        """Show a recorded entry.  Read-only until the diamond is pressed."""
        self._created = False
        self.pending_media_id = ""
        self.pending_title = ""
        self._entry = entry
        self._row = row
        self.rating.set_star_halves(entry.star_halves or 0)
        self.field.blockSignals(True)
        self.field.setPlainText(entry.log_text)
        self.field.blockSignals(False)
        self._foot = self._word_count()
        self.set_mode(self.RECORDED)

    def adopt(self, entry):
        """The row now exists — become its editor without moving.

        The band keeps ``LOG_BAND_NEW_H`` for the life of the create, because
        the alternative is the surface changing height under a caret that is
        mid-word.  It also keeps the title line, which is now the only thing
        naming what is being written about.
        """
        self._entry = entry
        self.watch_left.setEnabled(entry.watch_count > 1)
        self.set_mode(self.EDITING)

    def open_create(self, next_index: int, manual: bool = False):
        self._entry = None
        self._row = None
        self._created = True
        self.pending_media_id = ""
        self.pending_title = ""
        self._next_index = int(next_index)
        self.title_field.blockSignals(True)
        self.title_field.clear()
        self.title_field.blockSignals(False)
        self.year_field.clear()
        self.field.blockSignals(True)
        self.field.setPlainText("")
        self.field.blockSignals(False)
        self.rating.set_star_halves(0)
        self._foot = ""
        self.set_mode(self.MANUAL if manual else self.CREATE)

    def set_mode(self, mode: int):
        self._mode = mode
        editable = mode != self.RECORDED
        creating = mode in (self.CREATE, self.MANUAL)
        # ``_created`` and not ``creating``: once the first character has made
        # a row the mode is EDITING, but the band must not shrink out from
        # under the caret that made it.
        self.setFixedHeight(theme.LOG_BAND_NEW_H if (creating or self._created)
                            else theme.LOG_BAND_H)
        self.rating.set_read_only(not editable)
        for b in (self.rate_left, self.rate_right, self.enjoy_left,
                  self.enjoy_right, self.watch_left, self.watch_right):
            b.setVisible(editable)
        self.edit.setVisible(mode == self.RECORDED)
        self.field.setReadOnly(not editable)
        self.title_field.setVisible(mode == self.CREATE)
        self.year_field.setVisible(mode == self.MANUAL)
        self.manual_action.setVisible(creating)
        self.manual_action.set_label("Find a title" if mode == self.MANUAL
                                     else "Manual entry")
        self.attach_action.setVisible(
            mode == self.RECORDED and self._entry is not None
            and self._entry.is_manual)
        self.delete_action.setVisible(mode == self.EDITING)
        self.sync_actions()
        self.watch_left.setEnabled(
            self._entry is not None and self._entry.watch_count > 1)
        self._layout()
        self.update()
        if mode == self.MANUAL:
            self.title_field.setVisible(True)
            self.title_field.setFocus()
        elif mode == self.CREATE:
            self.title_field.setFocus()

    def can_log(self) -> bool:
        """Whether the create band names a title there is a row to make for.

        A library title counts only while the field still says what was
        picked; typed over, the pick is no longer what the line names.
        """
        if self._entry is not None:
            return False
        title = self.title_field.text().strip()
        if self._mode == self.MANUAL:
            return bool(title)
        return (self._mode == self.CREATE and bool(self.pending_media_id)
                and title == self.pending_title.strip())

    def sync_actions(self):
        """Show the text actions that would do something right now."""
        self.log_action.setVisible(self.can_log())
        self.clear_rating.setVisible(self._mode != self.RECORDED
                                     and self.rating.star_halves() > 0)

    def _toggle_manual(self):
        self.set_mode(self.CREATE if self._mode == self.MANUAL else self.MANUAL)

    # ------------------------------------------------------------- geometry
    def _lane_y(self, lane: int) -> int:
        base = theme.LOG_BAND_PAD[1]
        if self._mode in (self.CREATE, self.MANUAL):
            base += theme.LOG_TITLE_ROW_H + theme.SP_L
        return base + lane * theme.LOG_LANE_PITCH

    def _layout(self):
        lx = theme.LOG_LANE_X
        x0 = theme.LOG_TABLE_X
        for lane, (left, right) in enumerate(
                ((self.rate_left, self.rate_right),
                 (self.enjoy_left, self.enjoy_right),
                 (self.watch_left, self.watch_right))):
            y = self._lane_y(lane) + theme.SP_L
            left.move(lx[0] - x0, y)
            right.move(lx[4] - x0, y)
        self.edit.move(lx[0] - x0, self._lane_y(0) + theme.SP_L)
        self.rating.move(lx[1] - x0, self._lane_y(0) + theme.SP_L
                         + (theme.SHAPE_ICON - self.rating.height()) // 2)
        self.clear_rating.move(self.rating.x(), self._rating_foot_y())

        top = self._lane_y(0)
        inner_r = self.inner_right()
        self.field.setGeometry(theme.LOG_NOTE_X - x0, top + theme.SP_L,
                               theme.LOG_NOTE_W,
                               self.height() - top - theme.SP_L
                               - theme.LOG_ROW_H)
        foot_y = self.height() - theme.LOG_BAND_PAD[1] - theme.RAIL_HEAD_H
        self.attach_action.move(lx[0] - x0, foot_y)
        self.delete_action.move(
            theme.LOG_NOTE_X - x0 + theme.LOG_NOTE_W
            - self.delete_action.width(), foot_y)
        # Not ``Delete entry``'s slot: that one appears the moment the row is
        # made, and a double press must not log a title and delete it again.
        self.log_action.move(lx[0] - x0, foot_y)

        ty = theme.LOG_BAND_PAD[1] + theme.SP_L
        self.title_field.setGeometry(lx[0] - x0, ty, theme.LOG_TITLE_FIELD_W, 22)
        self.year_field.setGeometry(
            lx[0] - x0 + theme.LOG_TITLE_FIELD_W + theme.HEX_PAD_H, ty,
            theme.LOG_YEAR_FIELD_W, 22)
        self.manual_action.move(inner_r - self.manual_action.width(), ty)

    def _rating_foot_y(self) -> int:
        return round(self.rating.y() + self.rating.mark_rect(0).bottom()
                     + theme.SP_XS)

    def inner_right(self) -> int:
        """``LOG_BAND_INNER_R``, in band coordinates, for the band's real
        width — the band is the table's width, and that follows the frame."""
        return self.width() - theme.LOG_BAND_PAD[0]

    def wash_x(self) -> int:
        """The wash hangs from the interior's right edge, so the gap between
        it and the prose takes whatever the frame adds.  ``LOG_NOTE_W`` does
        NOT grow: it is the one width solved against what it holds (a 70-
        character measure), and a wider window is not a reason to break it."""
        return self.inner_right() - theme.LOG_WASH_D

    def resizeEvent(self, event):
        self._layout()
        super().resizeEvent(event)

    # -------------------------------------------------------------- writing
    def _write(self, ok: bool):
        if ok:
            self.committed.emit()

    def _ensure_row(self) -> bool:
        """**The first mark or the first character is what creates the row.**

        Not a Save button, and not an ``INSERT`` when the picker chose a title:
        ``log_index`` is never reused, so allocating one on a click that turns
        out to be a mis-click burns a number permanently in the only ordering
        the file has (§17.6).  So every mutator below routes through here, the
        page makes the row if there is enough to make one, and the band becomes
        its editor in place.
        """
        if self._entry is not None:
            return True
        if self._mode not in (self.CREATE, self.MANUAL, self.EDITING):
            return False
        self.create_requested.emit()
        return self._entry is not None

    def _on_rating(self, halves: int):
        self.sync_actions()
        self.update()
        if self._mode == self.RECORDED or self._log is None:
            return
        # Taking a mark off a create is not a reason to make its row.
        if not halves and self._entry is None:
            return
        if not self._ensure_row():
            return
        self._write(self._log.set_star_halves(self._account,
                                              self._entry.media_id, halves))

    def _step_rating(self, delta: int):
        self.rating.set_star_halves(max(0, self.rating.star_halves() + delta))

    def _step_enjoy(self, delta: int):
        if self._log is None or not self._ensure_row():
            return
        value = max(0, min(3, (self._entry.enjoyment_score or 0) + delta))
        self._write(self._log.set_enjoyment_score(self._account,
                                                  self._entry.media_id, value))

    def _step_watch(self, delta: int):
        if self._log is None or not self._ensure_row():
            return
        self._write(self._log.bump_watch_count(self._account,
                                               self._entry.media_id, delta))

    def _on_log_it(self):
        """Log the title as it stands, with whatever has or has not been said."""
        if self._log is None or not self.can_log():
            return
        if not self._ensure_row():
            self._foot = "not saved"
            self.update()
            return
        self.commit_prose()
        self._foot = "Logged · saved"
        self.committed.emit()

    def _on_typed(self):
        self._foot = self._word_count()
        if self._mode in (self.EDITING, self.CREATE, self.MANUAL):
            self._prose_clock.start()
        self.update()

    def commit_prose(self):
        """Blur, Escape, or 800 ms after the last keystroke — never per key."""
        self._prose_clock.stop()
        if self._log is None or self._mode == self.RECORDED:
            return
        if self.field.toPlainText().strip() and not self._ensure_row():
            return
        if self._entry is None:
            return
        if self._log.set_log_text(self._account, self._entry.media_id,
                                  self.field.toPlainText()):
            self._foot = self._word_count() + " · saved"
            self.committed.emit()
        elif not self._log.is_available():
            # ``NOT SAVED`` stays until the next successful write.  §2 has no
            # error role, so the foot line is the only place that can say it.
            self._foot = "not saved"
        self.update()

    def _word_count(self) -> str:
        n = len(self.field.toPlainText().split())
        return "%d word%s" % (n, "" if n == 1 else "s")

    def draft(self) -> tuple:
        """What the create band would write: title, year, rating, prose."""
        return (self.title_field.text().strip(), self.year_field.text().strip(),
                self.rating.star_halves(), self.field.toPlainText())

    def set_title(self, text: str):
        self.title_field.blockSignals(True)
        self.title_field.setText(text)
        self.title_field.blockSignals(False)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.commit_prose()
            self.closed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------- painting
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        box = QRectF(self.rect())
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
        p.drawPolygon(panel(box, theme.MENU_CHAMFER, theme.BORDER_W / 2))

        x0 = theme.LOG_TABLE_X
        lx = theme.LOG_LANE_X
        sec, ter = theme.TEXT_SECONDARY, theme.TEXT_TERTIARY
        live = self._mode != self.CREATE or bool(self.title_field.text())

        if self._mode in (self.CREATE, self.MANUAL):
            ty = theme.LOG_BAND_PAD[1]
            draw_text(p, QRectF(lx[0] - x0, ty - 2, 200, theme.RAIL_HEAD_H),
                      "Title", theme.T_MICRO, sec)
            if self._mode == self.MANUAL:
                draw_text(p, QRectF(lx[0] - x0 + theme.LOG_TITLE_FIELD_W
                                    + theme.HEX_PAD_H, ty - 2, 120,
                                    theme.RAIL_HEAD_H),
                          "Year", theme.T_MICRO, sec)
                tag = QRectF(lx[0] - x0 + theme.LOG_TITLE_FIELD_W
                             + theme.HEX_PAD_H + theme.LOG_YEAR_FIELD_W
                             + theme.SP_XL, ty + theme.SP_ML,
                             theme.LOG_MANUAL_TAG[0], theme.LOG_MANUAL_TAG[1])
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
                p.drawPolygon(panel(tag, theme.LOGGED_CHAMFER))
                draw_text(p, tag, "Manual", theme.T_MICRO,
                          theme.TEXT_ON_ACCENT, Qt.AlignCenter)
            # A hairline under an editable string, never a box — the rule
            # ``AccountNameField`` settled.
            p.setPen(QPen(QColor(theme.ACCENT_BASE if self.title_field.hasFocus()
                                 else theme.LINE_CONTROL), theme.RULE_W))
            fy = theme.LOG_BAND_PAD[1] + theme.SP_L + 26
            p.drawLine(QPointF(lx[0] - x0, fy),
                       QPointF(lx[0] - x0 + theme.LOG_TITLE_FIELD_W, fy))
            if self._mode == self.MANUAL:
                yx = lx[0] - x0 + theme.LOG_TITLE_FIELD_W + theme.HEX_PAD_H
                p.drawLine(QPointF(yx, fy),
                           QPointF(yx + theme.LOG_YEAR_FIELD_W, fy))
            draw_text(p, QRectF(0, ty - 2, self.inner_right(),
                                theme.RAIL_HEAD_H),
                      "Entry #%d" % self._next_index, theme.T_MICRO, ter,
                      Qt.AlignRight | Qt.AlignVCenter)

        labels = ("Star rating", "Enjoyment", "Watched")
        for lane, label in enumerate(labels):
            y = self._lane_y(lane)
            draw_text(p, QRectF(lx[0] - x0, y - 2, 220, theme.RAIL_HEAD_H),
                      label, theme.T_MICRO, sec if live else ter)

        entry = self._entry
        mid = lx[1] - x0 + theme.LOG_MARK_SLOT / 2.0
        y1 = self._lane_y(1) + theme.SP_L
        self._paint_enjoy_mark(p, mid, y1 + theme.SHAPE_ICON / 2.0,
                               entry.enjoyment_score if entry else None)
        draw_text(p, QRectF(lx[2] - x0, y1, 120, theme.SHAPE_ICON),
                  _ENJOY_LABEL.get(entry.enjoyment_score if entry else None),
                  theme.T_BUTTON, theme.TEXT_PRIMARY if live else ter)

        y0 = self._lane_y(0) + theme.SP_L
        halves = self.rating.star_halves()
        draw_text(p, QRectF(lx[2] - x0, y0, 90, theme.SHAPE_ICON),
                  "—" if not halves else "%g" % (halves / 2.0),
                  theme.T_NUMERAL, theme.TEXT_PRIMARY if live else ter)

        if not halves:
            draw_text(p, QRectF(self.rating.x(), self._rating_foot_y(),
                                theme.LOG_MARK_SLOT, theme.RAIL_HEAD_H),
                      "No rating", theme.T_MICRO, sec if live else ter)

        y2 = self._lane_y(2) + theme.SP_L
        draw_text(p, QRectF(lx[1] - x0, y2, theme.LOG_MARK_SLOT,
                            theme.SHAPE_ICON),
                  str(entry.watch_count) if entry else "1", theme.T_NUMERAL,
                  theme.TEXT_PRIMARY if live else ter, Qt.AlignCenter)
        draw_text(p, QRectF(lx[2] - x0, y2, 120, theme.SHAPE_ICON),
                  "times", theme.T_MICRO, sec if live else ter)

        # The divider, and its focus is the app's existing focus-hairline
        # language rather than a colour invented for this page.
        top = self._lane_y(0)
        p.setPen(QPen(QColor(theme.ACCENT_BASE) if self.field.hasFocus()
                      else QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
        p.drawLine(QPointF(theme.LOG_DIVIDER_X - x0, top),
                   QPointF(theme.LOG_DIVIDER_X - x0,
                           self.height() - theme.LOG_BAND_PAD[1]))
        draw_text(p, QRectF(theme.LOG_NOTE_X - x0, top - 2, 200,
                            theme.RAIL_HEAD_H),
                  "Writing", theme.T_MICRO, sec if live else ter)
        draw_text(p, QRectF(theme.LOG_NOTE_X - x0,
                            self.height() - theme.LOG_BAND_PAD[1]
                            - theme.RAIL_HEAD_H, 300, theme.RAIL_HEAD_H),
                  self._foot, theme.T_MICRO,
                  theme.ACCENT_BASE if self._foot.endswith("saved") else ter)

        wash_box = QRectF(self.wash_x(),
                          (self.height() - theme.LOG_WASH_D) / 2.0,
                          theme.LOG_WASH_D, theme.LOG_WASH_D)
        manual = (self._mode == self.MANUAL
                  or (entry is not None and entry.is_manual))
        if manual or self._row is None:
            p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.RULE_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(diamond(wash_box))
        else:
            p.save()
            path = QPainterPath()
            path.addPolygon(diamond(wash_box))
            p.setClipPath(path)
            wash.paint_wash(p, wash_box, self._row.wash_index)
            p.restore()
        p.end()

    def _paint_enjoy_mark(self, p, cx, cy, score):
        if not score:
            w, h = theme.LOGGED_HEX
            p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.BORDER_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(hexagon(QRectF(cx - w * 0.8, cy - h * 0.8,
                                         w * 1.6, h * 1.6), h * 0.8))
            return
        _nod(p, cx, cy, theme.LOG_RATING_MARK, int(score),
             QColor(theme.TEXT_PRIMARY))


# ================================================================= the page

class LogPage(QWidget):
    """Stack index 4 — the ledger, its editor and its spine.

    Holds only *selection* state, which is what makes the account-swap path one
    line: rebuild the list, close the band, go to the top, drop every facet.
    Everything else lives in ``user_log.db`` and is re-read.
    """

    home_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        #: Both logs, and which of them is open.  ``_log`` is always the open
        #: one, so nothing below can count or write across the two.
        self._logs = None
        self._kind = "movie"
        self._log = None
        self._profile = None
        #: The live account this page last drew, so ``_on_profile`` can tell a
        #: **swap** from the dozen other things that emit ``profile_changed``.
        #: ``None`` and not ``""``: an empty id is a real state (no account),
        #: and the first fill has to take the reset path whatever it finds.
        self._account_id = None
        self._library = None
        self._rows: tuple = ()
        self._sort = "recent"
        self._filters: dict = {}
        self._query = ""
        self._writing = False
        self._pending_attach = ""

        self.source_toggle = SourceToggle(self)
        self.source_toggle.source_changed.connect(self._on_source)
        self.new_button = HexButton("New entry", "plus", theme.LOG_NEW_W,
                                    theme.SHAPE_NAV, self, accent=True)
        self.new_button.clicked.connect(self.start_new_entry)
        self.filter_button = HexButton("Filter", "filter", theme.FILTER_W,
                                       theme.SHAPE_NAV, self)
        self.filter_button.clicked.connect(self._open_filter)
        self.sort_button = HexButton("Sort", None, theme.LOG_SORT_W,
                                     theme.SHAPE_NAV, self)
        self.sort_button.clicked.connect(self._open_sort)
        self.search = LogSearchBar(self)
        self.search.query_changed.connect(self._on_query)
        self.search.scope_changed.connect(self._on_scope)

        self.ledger = LedgerView(self)
        self.ledger.row_activated.connect(self._on_row)
        self.ledger.scrolled.connect(self._sync_spine)
        self.spine = ScrubSpine(self)
        self.spine.scrubbed.connect(self.ledger.set_scroll_fraction)
        self.spine.anchor_clicked.connect(
            lambda row: self.ledger.reveal(row, 0))

        self.band = EntryBand(self)
        self.band.hide()
        self.band.committed.connect(self._on_committed)
        self.band.closed.connect(self.close_band)
        self.band.title_query.connect(self._on_title_query)
        self.band.attach_requested.connect(self._begin_attach)
        self.band.create_requested.connect(self._materialise)
        self.band.delete_requested.connect(self._delete_entry)

        self.suggestions = TitleSuggestionMenu(theme.LOG_TITLE_FIELD_W, self)
        self.suggestions.suggestion_chosen.connect(self._on_suggestion)
        self.suggestions.hide()
        # Arrows, Page Up/Down, Return and Escape go to the panel while it is
        # open, exactly as in Explore's bar — the same ``handle_key``.
        self.band.title_field.installEventFilter(self)

        self.sort_menu = FlyoutMenu(list(LOG_SORTS), theme.LOG_MENU_W_SORT, self)
        self.sort_menu.set_markable(True)
        self.sort_menu.set_marks({self._sort})
        self.sort_menu.row_clicked.connect(self._on_sort)
        self.filter_menu = FlyoutMenu(list(LOG_FILTERS),
                                      theme.LOG_MENU_W_FILTER, self,
                                      has_submenu={k for k, _ in LOG_FILTERS
                                                   if k != "rewatched"})
        self.filter_menu.row_clicked.connect(self._on_filter_row)
        self._filter_level = ""

        self.home_button = HomeButton(self)
        self.home_button.clicked.connect(self.home_requested)

        self._terms: list = []
        self.setMinimumSize(theme.REF_W, theme.REF_H)

    # ------------------------------------------------------------- the wiring
    def set_logs(self, logs):
        """The window says who reads what; the page says what it does about a
        change — the same contract ``set_library`` has."""
        if self._logs is not None:
            try:
                self._logs.log_changed.disconnect(self.rebuild)
            except (TypeError, RuntimeError):
                pass
        self._logs = logs
        self._log = logs.for_kind(self._kind) if logs is not None else None
        if logs is not None:
            logs.log_changed.connect(self.rebuild)
        self._arm_band()
        self.rebuild()

    def kind(self) -> str:
        """``movie`` or ``tv`` — which log is open."""
        return self._kind

    def show_kind(self, kind: str):
        self.source_toggle.set_source("tv" if kind == "tv" else "movies")

    def _on_source(self, source: str):
        """The other log.  A swap in every sense but the account, so it resets
        what an account swap resets: a filter chosen for the films says nothing
        about the shows."""
        # Closed first: it saves the open entry's words, into the log they
        # belong to.
        self.close_band()
        self._kind = "tv" if source == "tv" else "movie"
        if self._logs is not None:
            self._log = self._logs.for_kind(self._kind)
        self._reset_view()

    def set_profile(self, profile):
        if self._profile is not None:
            try:
                self._profile.profile_changed.disconnect(self._on_profile)
            except (TypeError, RuntimeError):
                pass
        self._profile = profile
        if profile is not None:
            profile.profile_changed.connect(self._on_profile)
        # A new profile object is a swap by definition, whatever the id says —
        # forcing the comparison in ``_on_profile`` to miss is what makes the
        # first fill go down the full-reset path.
        self._account_id = None
        self._on_profile()
        self._arm_band()

    def set_library(self, library):
        if self._library is not None:
            try:
                self._library.library_changed.disconnect(self.rebuild)
            except (TypeError, RuntimeError):
                pass
        self._library = library
        if library is not None:
            library.library_changed.connect(self.rebuild)
        self.rebuild()

    def _account(self) -> str:
        return (self._profile.live_account_id()
                if self._profile is not None else "")

    def _arm_band(self):
        """Hand the band the store and the account it writes into.

        Called from **both** setters and from every swap, because the band
        needs the pair and the two arrive independently — and a band holding
        one of them writes nothing at all, silently.  That is exactly what
        happened: ``set_log`` had no caller for a whole build, every mutator
        took its ``self._log is None`` branch, and the page rendered perfectly
        while recording nothing.  A screenshot cannot see a no-op.
        """
        self.band.set_log(self._log, self._account())

    def _on_profile(self):
        """A swap changes which log this page should be showing **without the
        log changing at all** — which is why this page listens to both.

        **``profile_changed`` is not a swap**, and treating it as one is what
        this guard fixes. It fires on every watchlist toggle, every Top 4 edit
        and once per pause during playback (``set_resume``) — so filtering the
        log, going Home, adding one title and coming back used to lose every
        facet, the search text and the scroll. Explore has carried the same
        ``_account_id`` comparison since §19.1's Decision 2; this page was
        written before it and never got one.

        A write on the SAME account still rebuilds — the rows may have changed
        — it just keeps the view the user built.
        """
        account = self._account()
        if account == self._account_id:
            self.rebuild()
            return

        self._account_id = account
        self.close_band()
        self._reset_view()

    def _reset_view(self):
        """Every facet off, the search empty, the top of the open log."""
        for menu in (self.sort_menu, self.filter_menu):
            menu.hide()
        self.sort_button.set_active(False)
        self.filter_button.set_active(False)
        self._filters = {}
        self._query = ""
        self.search.edit.blockSignals(True)
        self.search.edit.clear()
        self.search.edit.blockSignals(False)
        self._arm_band()
        self.rebuild()
        self.ledger.set_scroll(0)

    # -------------------------------------------------------------- the join
    def rebuild(self):
        rows = []
        log, lib = self._log, self._library
        account = self._account()
        if log is not None and account:
            entries = log.entries(account)
            refs = [MediaRef(media_id=e.media_id, media_title=e.media_title)
                    for e in entries if not e.is_manual]
            items = {}
            if lib is not None and refs:
                for item in lib.hydrate_all(refs):
                    if item is not None:
                        items[item.media_id] = item
            for e in entries:
                item = items.get(e.media_id)
                rows.append(LedgerRow(
                    media_id=e.media_id, log_index=e.log_index,
                    title=e.media_title or (item.title_text if item else ""),
                    year=(e.manual_year if e.is_manual
                          else (item.year if item else None)),
                    kind_text=("MANUAL" if e.is_manual else
                               ("TV" if self._kind == "tv" else "FILM")),
                    star_halves=e.star_halves, enjoyment=e.enjoyment_score,
                    watch_count=e.watch_count, note=e.log_text,
                    is_manual=e.is_manual,
                    wash_index=wash_index_for(e.media_id)))
        self._rows = tuple(rows)
        self._apply()

    def _apply(self):
        """Filter, search, sort, and put the view back where it was.

        **The last clause is the one that was missing.** ``_apply`` is reached
        from a filter, a sort and a search keystroke — but also from *every
        write*, because ``log_changed`` runs ``rebuild()``. And
        ``LedgerView.set_rows`` resets the scroll and the lit row while leaving
        ``_band_row`` pointing into the list it has just replaced. So one press
        of the watch chevron threw the ledger to the top, left a 264 px hole
        reserved under whatever row now held that index, and moved the open
        band off the bottom of the page — the entry you were reading, gone,
        from a control inside it.

        Re-anchored by ``media_id`` and never by index, for the reason
        ``HomePage.refresh_rails`` gives: an index is a position in a list that
        has just been rebuilt, and one new entry shifts every one of them.
        """
        open_entry = self.band.entry() if self.band.isVisible() else None
        anchor = open_entry.media_id if open_entry is not None else ""
        was_at = self.ledger.scroll_value()

        rows = [r for r in self._rows if self._passes(r)]
        rows = [self._with_hit(r) for r in rows]
        rows = [r for r in rows if r is not None]
        rows.sort(key=self._sort_key)
        self.ledger.set_rows(rows)

        # Restored for a filter and a sort too, not only for a write.
        # ``set_scroll`` clamps to the new extent, so a list that shrank lands
        # at its own end rather than somewhere impossible — and staying at the
        # same depth reads as the same page re-ordered, which is what it is.
        self.ledger.set_scroll(was_at)
        if anchor:
            index = next((i for i, r in enumerate(rows)
                          if r.media_id == anchor), -1)
            if index < 0:
                # The entry left the list this page is showing — a filter now
                # excludes it, or it was deleted underneath. The band has
                # nothing to sit under, so it goes rather than hanging over a
                # stranger's row.
                self.close_band()
            else:
                self.ledger.set_lit_row(index)
                self.ledger.reveal(index, theme.LOG_BAND_SLOT)
                self.ledger.set_band(index, self.band.height())
                self._place_band()

        self._rebuild_terms()
        self._rebuild_anchors(rows)
        self.update()

    def _passes(self, row: LedgerRow) -> bool:
        f = self._filters
        if f.get("rewatched") and row.watch_count < 2:
            return False
        band = f.get("rating")
        if band:
            lo, hi = band
            if not (lo <= (row.star_halves or 0) <= hi):
                return False
        want = f.get("enjoyment")
        if want is not None and (row.enjoyment or 0) != want:
            return False
        decade = f.get("year")
        if decade is not None and (row.year is None
                                   or row.year // 10 * 10 != decade):
            return False
        return True

    def _with_hit(self, row: LedgerRow):
        """Attach the search hit, or drop the row.

        The window around a match is computed here and not at paint time,
        because a paint event runs on every wheel notch and a search does not.
        """
        q = self._query.lower()
        if not q:
            return row
        title = row.title.lower()
        at = title.find(q)
        if at >= 0:
            return replace(row, hit=("title", at, at + len(q)))
        if self._writing:
            note = row.note.lower()
            at = note.find(q)
            if at >= 0:
                # Show the window *around* the hit rather than the note's
                # opening — a match you cannot see is a match you cannot trust.
                start = max(0, at - 24)
                text = ("…" if start else "") + row.note[start:]
                shift = at - start + (1 if start else 0)
                return replace(row, note=text,
                               hit=("note", shift, shift + len(q)))
        return None

    def _sort_key(self, row: LedgerRow):
        if self._sort == "oldest":
            return (row.log_index,)
        if self._sort == "rating":
            return (-(row.star_halves or 0), -row.log_index)
        if self._sort == "enjoyment":
            # ``or 0`` and not a separate NULL arm, exactly as ``rating`` does
            # it: the scale is 1 down / 2 level / 3 up (§17.5), so an unscored
            # entry sorts BELOW a thumbs-down — which is the honest place for
            # it.  "Said nothing" is not a milder version of "did not like it".
            return (-(row.enjoyment or 0), -row.log_index)
        if self._sort == "watched":
            return (-row.watch_count, -row.log_index)
        if self._sort == "title":
            return (row.sort_title(), -row.log_index)
        if self._sort == "year":
            return (-(row.year or 0), -row.log_index)
        if self._sort == "kind_manual_first":
            # Newest-first inside each of the three groups, which is every
            # other key's secondary too — the page has one tiebreak.
            return (_KIND_SORT_RANK.get(row.kind_text, len(_KIND_SORT_RANK)),
                    -row.log_index)
        return (-row.log_index,)

    # ------------------------------------------------------------ the header
    def _rebuild_terms(self):
        """The filter line — the page's single canonical record of state.

        Every active facet is a removable term, and clicking one turns its
        source control off with it.  It costs zero vertical band because it
        sits in Explore's own count slot.
        """
        for t in self._terms:
            t.deleteLater()
        self._terms = []
        x = theme.LOG_TABLE_X
        for key, label in self._term_labels():
            action = TextAction(label, self, role=theme.T_MICRO)
            action.clicked.connect(lambda _=False, k=key: self._drop_term(k))
            action.move(x, theme.EXPLORE_COUNT_Y - 4)
            action.show()
            self._terms.append(action)
            x += action.width() + theme.SP_L

    def _term_labels(self):
        out = []
        if self._query:
            out.append(("query", '"%s" IN %s' % (
                self._query.upper(),
                "TITLE+WRITING" if self._writing else "TITLE")))
        f = self._filters
        if f.get("rewatched"):
            out.append(("rewatched", "REWATCHED"))
        if f.get("rating") is not None:
            out.append(("rating", f.get("rating_label", "RATED")))
        if f.get("enjoyment") is not None:
            out.append(("enjoyment",
                        _ENJOY_LABEL[f["enjoyment"] or None].upper()))
        if f.get("year") is not None:
            out.append(("year", decade_label(f["year"]).upper()))
        return out

    def _drop_term(self, key: str):
        if key == "query":
            self.search.edit.clear()
            return
        self._filters.pop(key, None)
        self._filters.pop("rating_label", None) if key == "rating" else None
        self._apply()

    def _on_query(self, text: str):
        self._query = text.strip()
        self._apply()

    def _on_scope(self, on: bool):
        self._writing = bool(on)
        self._apply()

    def _open_sort(self):
        self._place_menu(self.sort_menu, self.sort_button)

    def _on_sort(self, key: str):
        self._sort = key
        self.sort_menu.set_marks({key})
        self.sort_menu.hide()
        self.sort_button.set_active(False)
        self._apply()

    def _open_filter(self):
        self._filter_level = ""
        self.filter_menu.set_rows(list(LOG_FILTERS),
                                  has_submenu={k for k, _ in LOG_FILTERS
                                               if k != "rewatched"})
        self.filter_menu.set_markable(True)
        self.filter_menu.set_marks(self._marked_dimensions())
        self._place_menu(self.filter_menu, self.filter_button)

    def _marked_dimensions(self) -> set:
        return {k for k, _label in LOG_FILTERS
                if self._filters.get(k) is not None}

    def _on_filter_row(self, key: str):
        """A drill-down, not a cascade — and that is recorded rather than lax.

        Explore's Filter opens submenus, but that cascade lives in
        ``explore_page.py`` as page code and not in ``FlyoutMenu``, so
        "reuse it verbatim" was never available: copying it would be §11.7's
        two-row-painters mistake with a hundred and fifty lines instead of ten.
        ``set_rows`` is already in the shared control, so the same flyout
        changes what it holds.  A trackpad and a keyboard both reach it.
        """
        if key == "..back":
            self._open_filter()
            return
        if not self._filter_level:
            if key == "rewatched":
                self._filters["rewatched"] = not self._filters.get("rewatched")
                self.filter_menu.hide()
                self.filter_button.set_active(bool(self._marked_dimensions()))
                self._apply()
                return
            self._filter_level = key
            self.filter_menu.set_rows(
                [("..back", "‹ Filter")] + self._options_for(key))
            self.filter_menu.set_markable(True)
            self.filter_menu.set_marks(self._marked_option(key))
            return
        self._choose_option(self._filter_level, key)
        self.filter_menu.hide()
        self.filter_button.set_active(bool(self._marked_dimensions()))
        self._apply()

    def _options_for(self, dimension: str) -> list:
        if dimension == "rating":
            return [(k, label) for k, label, _ in _RATING_BANDS]
        if dimension == "enjoyment":
            return list(_ENJOY_ROWS)
        if dimension == "year":
            years = sorted({r.year // 10 * 10 for r in self._rows if r.year},
                           reverse=True)
            return [("any", "Any")] + [(str(d), decade_label(d)) for d in years]
        # Genre was the fall-through here until 2026-08-24, which meant an
        # unknown dimension quietly rendered as a genre list.  Every dimension
        # in ``LOG_FILTERS`` that has options is named above; anything else has
        # none, and says so.
        return []

    def _marked_option(self, dimension: str) -> set:
        value = self._filters.get(dimension)
        if value is None:
            return {"any"}
        if dimension == "rating":
            for k, _label, band in _RATING_BANDS:
                if band == value:
                    return {k}
            return set()
        if dimension == "year":
            return {str(value)}
        if dimension == "enjoyment":
            return {"none" if value == 0 else str(value)}
        return set()

    def _choose_option(self, dimension: str, key: str):
        self._filter_level = ""
        if key == "any":
            self._filters.pop(dimension, None)
            self._filters.pop("rating_label", None) if dimension == "rating" \
                else None
            return
        if dimension == "rating":
            for k, label, band in _RATING_BANDS:
                if k == key:
                    self._filters["rating"] = band
                    self._filters["rating_label"] = label.upper()
            return
        if dimension == "enjoyment":
            self._filters["enjoyment"] = 0 if key == "none" else int(key)
            return
        if dimension == "year":
            self._filters["year"] = int(key)
            return

    def _place_menu(self, menu, button):
        menu.move(button.x(), theme.EXPLORE_RULE_Y)
        menu.set_max_height(self.height() - theme.EXPLORE_RULE_Y - theme.SP_XL)
        menu.show()
        menu.raise_()
        button.set_active(True)

    # -------------------------------------------------------------- the band
    def _on_row(self, media_id: str):
        if self._pending_attach:
            return
        if self.band.isVisible() and self.band.entry() is not None \
                and self.band.entry().media_id == media_id:
            self.close_band()
            return
        entry = self._log.entry(self._account(), media_id) if self._log else None
        if entry is None:
            return
        row = next((r for r in self.ledger.rows() if r.media_id == media_id),
                   None)
        index = self.ledger.lit_row()
        self.ledger.reveal(index, theme.LOG_BAND_SLOT)
        self.band.open_on(entry, row)
        self.band.setFixedWidth(self.table_w())
        self.band.show()
        self.band.raise_()
        self.ledger.set_band(index, self.band.height())
        self._place_band()

    def close_band(self):
        self.band.commit_prose()
        self.band.hide()
        self.suggestions.hide()
        self._pending_attach = ""
        self.ledger.set_band(-1, 0)

    def table_w(self) -> int:
        """§8.12's table at this page's width — ``theme.log_table_w``."""
        return theme.log_table_w(self.width())

    def _place_band(self):
        # An open band is the table's width, and a band left open while the
        # window was maximised from another page has to follow it like every
        # other bar here.  ``isHidden`` and not ``isVisible``: on a page that
        # is not showing, ``isVisible`` is False for an open band too.
        if not self.band.isHidden() and self.band.width() != self.table_w():
            self.band.setFixedWidth(self.table_w())
        if not self.band.isVisible():
            return
        y = self.ledger.y() + self.ledger.band_y()
        self.band.move(theme.LOG_TABLE_X, round(y))

    def _on_committed(self):
        # The band never repaints from its own click: the write lands, the
        # signal comes back, and the page rebuilds from the file (§10.4).
        entry = self.band.entry()
        if entry is not None and self._log is not None:
            self.band._entry = self._log.entry(self._account(),
                                               entry.media_id) or entry
        self.band.update()

    # ------------------------------------------------------------ new entry
    def start_new_entry(self):
        if self._log is None or not self._account():
            return
        self.close_band()
        self.ledger.set_scroll(0)
        self.band.open_create(self._log.next_log_index(self._account()))
        self.band.setFixedWidth(self.table_w())
        self.band.show()
        self.band.raise_()
        # −1 is "above row zero": the create band has no row to hang under, so
        # it opens the hole at the very top rather than covering what is there.
        self.ledger.set_band(-1, self.band.height())
        self._place_band()

    def eventFilter(self, obj, event):
        if (obj is self.band.title_field
                and event.type() == event.Type.KeyPress
                and self.suggestions.handle_key(event)):
            return True
        return super().eventFilter(obj, event)

    def _on_title_query(self, text: str):
        if self._library is None or len(text) < theme.SUGGEST_MIN_CHARS:
            self.suggestions.hide()
            return
        items = self._library.suggest_titles(text)
        if not self._pending_attach:
            # Only this log's own kind.  An attach offers both: the entry is
            # already in this log, and IMDb files some films as television.
            items = tuple(i for i in items
                          if self._library.log_kind(i) == self._kind)
        if not items:
            self.suggestions.hide()
            return
        self.suggestions.set_items(items)
        logged = (self._logs.logged_library_ids(self._account())
                  if self._logs else frozenset())
        self.suggestions.set_markable(True)
        # A title you have already logged carries the mark, so you learn it
        # before you pick rather than after.
        self.suggestions.set_marks({i.media_id for i in items
                                    if i.media_id in logged})
        self.suggestions.move(theme.LOG_LANE_X[0],
                              self.band.y() + theme.LOG_BAND_PAD[1]
                              + theme.LOG_TITLE_ROW_H + theme.SP_S)
        self.suggestions.set_max_height(
            self.height() - self.suggestions.y() - theme.SP_XL)
        self.suggestions.show()
        self.suggestions.raise_()

    def _on_suggestion(self, media_id: str):
        self.suggestions.hide()
        account = self._account()
        if self._log is None or not account:
            return
        item = self.suggestions.item_for(media_id)
        title = getattr(item, "title_text", "") or media_id
        other = self._logs.for_title(account, media_id, self._kind)
        if other is not self._log:
            # Logged already, on the other side: a second entry here would put
            # one title in both logs.  Shown instead, attach or not.
            self.close_band()
            self.show_kind(other.kind)
            self._reveal_entry(media_id)
            return
        if self._pending_attach:
            self._log.attach(account, self._pending_attach, media_id, title)
            self._pending_attach = ""
            self.close_band()
            return
        existing = self._log.entry(account, media_id)
        if existing is not None:
            # Choosing an already-logged title does not create a second row —
            # the primary key forbids it — so the band becomes that entry's
            # editor and the ledger scrolls it into view.
            self.close_band()
            self._reveal_entry(media_id)
            return
        # Held, not written.  Nothing is INSERTed until the first mark or the
        # first character — see ``EntryBand._ensure_row``.
        self.band.set_title(title)
        self.band.pending_media_id = media_id
        self.band.pending_title = title
        self.band.sync_actions()
        self.band.update()

    def _materialise(self):
        """Make the row the create band has been collecting, if there is one.

        Called from the band's own mutators rather than from a button, because
        §17.6's rule is that an abandoned create allocates nothing: a
        ``log_index`` spent on a mis-click is a permanent hole in the only
        ordering the file has.  Refusing quietly when there is not enough yet
        is therefore correct — the user has typed a rating with no title, and
        the next keystroke will ask again.
        """
        if self._log is None or self.band.entry() is not None:
            return
        account = self._account()
        if not account:
            return
        # The rating goes in with the row: one picked before the title was is
        # already on the band, and no later change would come to write it.
        title, year, halves, _prose = self.band.draft()
        if self.band.mode() == self.band.MANUAL:
            if not title:
                return
            entry = self._log.add_manual_entry(account, title, year or None,
                                               star_halves=halves or None)
        else:
            media_id = self.band.pending_media_id
            if not media_id:
                return
            entry = self._log.add_entry(account, media_id,
                                        self.band.pending_title or title,
                                        star_halves=halves or None)
        if entry is not None:
            self.band.adopt(entry)

    def _reveal_entry(self, media_id: str):
        for i, row in enumerate(self.ledger.rows()):
            if row.media_id == media_id:
                self.ledger._set_lit(i)
                self._on_row(media_id)
                return

    def _begin_attach(self):
        entry = self.band.entry()
        if entry is None or not entry.is_manual:
            return
        self._pending_attach = entry.media_id
        self.band.title_field.setVisible(True)
        self.band.title_field.setFocus()
        self._on_title_query(entry.media_title[:12])

    def _delete_entry(self):
        entry = self.band.entry()
        if entry is None or self._log is None:
            return
        self._log.delete_entry(self._account(), entry.media_id)
        self.close_band()

    # ------------------------------------------------------------- the spine
    def _sync_spine(self):
        self.spine.set_fraction(self.ledger.scroll_fraction())
        self._place_band()

    def _rebuild_anchors(self, rows):
        """Semantic anchors, re-vocabularised per sort and placed where each
        bucket **begins**, so their spacing is itself the distribution.

        The merge rule is geometric rather than proportional: an anchor landing
        within ``LOG_ANCHOR_GAP`` of the one above it merges upward, which is
        what stops data from putting two hit boxes closer than ``HIT_MIN``.

        **Only the semantic sorts also carry ``LOG_ANCHORS_MAX``.**  Their
        count is data and needs a ceiling; a ruler every ``LOG_ORDINAL_STEP``
        spaces itself, and a count cap there would take the first eight and
        leave the whole lower gutter blank on a long log rather than thinning
        the ruler evenly, which is what the gap rule does.
        """
        n = len(rows)
        if n < 2:
            self.spine.set_anchors(())
            self.spine.set_history(())
            return
        if self._sort in LOG_ORDINAL_SORT_KEYS:
            candidates, cap = self._ordinal_anchors(rows), 0
        else:
            seen = set()
            candidates = []
            for i, row in enumerate(rows):
                label = self._bucket_label(row)
                if label and label not in seen:
                    seen.add(label)
                    candidates.append((label, i / float(n - 1), i))
            cap = theme.LOG_ANCHORS_MAX
        anchors = []
        min_gap = theme.LOG_ANCHOR_GAP / self.spine.track_span()
        for item in candidates:
            if anchors and item[1] - anchors[-1][1] < min_gap:
                continue
            anchors.append(item)
            if cap and len(anchors) >= cap:
                break
        self.spine.set_anchors(anchors)

        if len(rows) < len(self._rows):
            top = max((r.log_index for r in self._rows), default=1)
            self.spine.set_history(sorted(
                1.0 - (r.log_index - 1) / float(max(1, top - 1)) for r in rows))
        else:
            self.spine.set_history(())

    def _ordinal_anchors(self, rows) -> list:
        """Every multiple of ``LOG_ORDINAL_STEP`` the list spans, on the row
        that holds it.

        **Not the first row of a bucket.**  That is what this was, and with
        2,157 entries newest-first it put the anchor reading ``#2000`` on row
        zero — entry ``#2157``, a hundred and fifty-seven rows above the one it
        names — whereupon the next boundary, ``#1500``, missed the 44 px gap
        test by 2.7 px and was dropped.  Four evenly spaced marks were showing
        as three unevenly spaced ones, and the top one was a lie.

        A boundary can have no row of its own: deleting an entry never frees
        its ordinal (§17.7), so ``#1500`` may be a hole.  The anchor then goes
        on the first row that reaches or passes it, which is the row the eye
        lands on looking for it.  ``i`` is carried across the loop because the
        marks run in the list's own direction, so it only ever moves forward.
        """
        step = theme.LOG_ORDINAL_STEP
        n = len(rows)
        descending = rows[0].log_index >= rows[-1].log_index
        lo = min(rows[0].log_index, rows[-1].log_index)
        hi = max(rows[0].log_index, rows[-1].log_index)
        marks = (range(hi // step * step, lo - 1, -step) if descending
                 else range((lo + step - 1) // step * step, hi + 1, step))
        out, i = [], 0
        for mark in marks:
            if mark < lo or mark > hi:
                continue
            while i < n and ((rows[i].log_index > mark) if descending
                             else (rows[i].log_index < mark)):
                i += 1
            if i >= n:
                break
            out.append(("#%d" % mark, i / float(n - 1), i))
        return out

    def _bucket_label(self, row: LedgerRow) -> str:
        """The value ``row`` buckets under — for the SEMANTIC sorts only.

        The two ordinal sorts are not answered here: ``#n`` is a ruler and not
        a value, and it is placed against the ordinal itself by
        ``_ordinal_anchors``.  A sort key answered by neither gets no anchors,
        which is quiet rather than wrong — and is why the two lists sit next to
        each other at the top of this file.
        """
        if self._sort == "rating":
            return "—" if not row.star_halves else "%g" % (row.star_halves / 2.0)
        if self._sort == "watched":
            return "×%d" % row.watch_count
        if self._sort == "title":
            return (row.sort_title()[:1] or "").upper()
        if self._sort == "year":
            return decade_label(row.year // 10 * 10) if row.year else "—"
        if self._sort == "enjoyment":
            return _ENJOY_LABEL[row.enjoyment or None][:3].upper()
        if self._sort == "kind_manual_first":
            # The cell's own word where it fits the gutter — the anchor and the
            # column agree, and the gap rule cannot crowd three buckets.
            return _KIND_ANCHOR_LABEL.get(row.kind_text, row.kind_text[:3])
        return ""

    # ------------------------------------------------------------- painting
    def resizeEvent(self, event):
        # The toggle stands where Explore's does, and the hexagons follow it.
        self.source_toggle.move(theme.SP_PAGE - theme.SRC_OVERHANG,
                                theme.EXPLORE_AXIS_Y - theme.SHAPE_ENTRY // 2)
        self.new_button.move(theme.SP_PAGE + theme.SRC_W + theme.SP_2XL,
                             theme.EXPLORE_AXIS_Y - theme.SHAPE_NAV // 2)
        self.filter_button.move(self.new_button.x() + theme.LOG_NEW_W
                                + theme.SP_2XL,
                                theme.EXPLORE_AXIS_Y - theme.SHAPE_NAV // 2)
        self.sort_button.move(self.filter_button.x() + theme.FILTER_W
                              + theme.SP_M,
                              theme.EXPLORE_AXIS_Y - theme.SHAPE_NAV // 2)
        # §8.12 follows the frame (2026-10-27): the search bar, the header
        # rule, the table and its band, and the spine all end where the Home
        # diamond's column does.  They were pinned to the artboard, so on a
        # maximised window the whole page stopped at x 1400.
        self.search.move(theme.log_search_x(self.width()),
                         theme.EXPLORE_AXIS_Y - theme.SHAPE_NAV // 2)
        self.ledger.setGeometry(0, theme.LOG_BODY_Y + theme.LOG_ROW_H,
                                theme.LOG_TABLE_X + self.table_w(),
                                max(0, self.height() - theme.LOG_BODY_Y
                                    - theme.LOG_ROW_H))
        # ``LOG_SPINE_BOTTOM``'s arithmetic re-run against the window rather
        # than the token itself, which is the ``REF_H`` instance of it.  The
        # Home button three lines below has always placed itself from
        # ``self.height()``; the spine did not, so on any window taller than
        # 900 the bar stopped short of the list it indexes — 294 px short at
        # 1080 — while the diamond it is supposed to terminate in moved down.
        spine_bottom = (self.height() - theme.SP_PAGE - theme.SHAPE_ENTRY
                        - theme.SP_ML)
        was_track = self.spine.height()
        axis = theme.log_spine_axis(self.width())
        self.spine.set_axis(axis)
        self.spine.setGeometry(
            round(axis - theme.LOG_SPINE_HIT / 2.0
                  - theme.LOG_ANCHOR_W - theme.LOG_SPINE_TICK - theme.SP_SM),
            theme.LOG_SPINE_TOP,
            round(theme.LOG_ANCHOR_W + theme.LOG_SPINE_TICK + theme.SP_SM
                  + theme.LOG_SPINE_HIT),
            max(1, spine_bottom - theme.LOG_SPINE_TOP))
        # The rule that thins the anchors is measured in **pixels of track**,
        # so the anchor set is a function of the spine's height — and this is
        # the only place that changes.  Without this line a page filled before
        # it was ever sized keeps the anchors it worked out against a
        # default-sized spine: 2,157 entries came back with one anchor instead
        # of four, and nothing later recomputed them.
        if self.spine.height() != was_track and self.ledger.rows():
            self._rebuild_anchors(list(self.ledger.rows()))
        off = (theme.HOME_SCRIM - theme.SHAPE_ENTRY) // 2
        self.home_button.move(
            self.width() - theme.SP_PAGE - theme.SHAPE_ENTRY - off,
            self.height() - theme.SP_PAGE - theme.SHAPE_ENTRY - off)
        self.home_button.raise_()
        self._place_band()
        super().resizeEvent(event)

    def mousePressEvent(self, event):
        # Click-away dismissal: a flyout is a child of the page rather than a
        # popup window, so nothing grabs the mouse and this is where a click
        # outside one has to be noticed.
        for menu in (self.sort_menu, self.filter_menu, self.suggestions):
            if menu.isVisible() and not menu.geometry().contains(
                    event.position().toPoint()):
                menu.hide()
        self.sort_button.set_active(False)
        self.filter_button.set_active(bool(self._marked_dimensions()))
        super().mousePressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(theme.SURFACE_PAGE))

        x0, w = theme.LOG_TABLE_X, self.table_w()
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
        p.drawLine(QPointF(x0, theme.EXPLORE_RULE_Y),
                   QPointF(self.width() - theme.SP_PAGE, theme.EXPLORE_RULE_Y))

        total = len(self._rows)
        shown = len(self.ledger.rows())
        noun = "TV SHOW" if self._kind == "tv" else "FILM"
        nouns = noun if total == 1 else noun + "S"
        tail = ("NO %sS YET" % noun if not total else
                ("%s%d OF %s %s" % ("— " if self._terms else "",
                                    shown, "{:,}".format(total), nouns))
                if shown != total else
                "%s%s %s · %d REWATCHED"
                % ("— " if self._terms else "ALL — ", "{:,}".format(total),
                   nouns,
                   sum(1 for r in self._rows if r.watch_count >= 2)))
        draw_text(p, QRectF(x0, theme.EXPLORE_COUNT_Y - 4, w,
                            theme.RAIL_HEAD_H),
                  tail, theme.T_MICRO, theme.TEXT_TERTIARY,
                  Qt.AlignRight | Qt.AlignVCenter)

        self._paint_heads(p)
        if total and not shown:
            draw_text(p, QRectF(theme.LOG_COLS[2][0], theme.LOG_BODY_Y
                                + theme.LOG_ROW_H + theme.SP_L, 600,
                                theme.LOG_ROW_H),
                      "No entries match", theme.T_MICRO, theme.TEXT_SECONDARY)
        elif not total:
            draw_text(p, QRectF(theme.LOG_COLS[2][0], theme.LOG_BODY_Y
                                + theme.LOG_ROW_H + theme.SP_L, 600,
                                theme.LOG_ROW_H),
                      "No %s logged yet — press New entry"
                      % ("TV shows" if self._kind == "tv" else "films"),
                      theme.T_MICRO,
                      theme.TEXT_SECONDARY)
        p.end()

    def _paint_heads(self, p: QPainter):
        """The column heads, and the sort triangle on whichever one is active.

        Two doors to one state: the heads are direct manipulation and the Sort
        flyout names the six orders in words.  They write one field and both
        show it, so this is not the two-places-showing-state problem the filter
        line exists to prevent.
        """
        # Nine, and their positions are ``SORT_COLS``' business — the second of
        # the three index facts §19.7 names.  ``assert`` rather than a comment,
        # because a head list one shorter than the column table draws every
        # label one cell left and looks like a spacing bug.
        heads = ("No.", "", "Title", "Year", "Kind", "Rating",
                 "Enjoy", "Seen", "Writing")
        cols = theme.log_cols(self.table_w())
        assert len(heads) == len(cols)
        y = theme.LOG_BODY_Y
        for i, label in enumerate(heads):
            if not label:
                continue
            x, w = cols[i]
            active = LedgerView.SORT_COLS.get(i) == self._sort
            colour = theme.TEXT_PRIMARY if active else theme.TEXT_SECONDARY
            if i == 0:
                draw_text(p, QRectF(x + theme.SP_ML, y, w - theme.SP_2XL,
                                    theme.LOG_ROW_H), label, theme.T_MICRO,
                          colour, Qt.AlignRight | Qt.AlignVCenter)
                if active:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
                    p.drawPolygon(triangle(x + 5, y + theme.LOG_ROW_H / 2.0,
                                           theme.RAIL_BULLET[0],
                                           theme.RAIL_BULLET[1] - 2, "down"))
                continue
            draw_text(p, QRectF(x, y, w, theme.LOG_ROW_H), label,
                      theme.T_MICRO, colour)
            if active:
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
                p.drawPolygon(triangle(
                    x + text_width(label, theme.T_MICRO) + theme.SP_S,
                    y + theme.LOG_ROW_H / 2.0, theme.RAIL_BULLET[0],
                    theme.RAIL_BULLET[1] - 2, "down"))
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
        p.drawLine(QPointF(theme.LOG_TABLE_X, y + theme.LOG_ROW_H),
                   QPointF(theme.LOG_TABLE_X + self.table_w(),
                           y + theme.LOG_ROW_H))
        if self.ledger.rows():
            first = self.ledger._first + 1
            last = min(len(self.ledger.rows()),
                       first + theme.LOG_ROWS_FULL - 1)
            draw_text(p, QRectF(theme.LOG_TABLE_X, y, self.table_w(),
                                theme.LOG_ROW_H),
                      "Showing %d–%d" % (first, last), theme.T_MICRO,
                      theme.TEXT_TERTIARY, Qt.AlignRight | Qt.AlignVCenter)

    def mouseReleaseEvent(self, event):
        """A press on a column head sorts.  Click again to flip is not offered:
        each key has one natural direction and a second one would need a second
        mark to say which it was in."""
        if theme.LOG_BODY_Y <= event.position().y() < theme.LOG_BODY_Y \
                + theme.LOG_ROW_H:
            x = event.position().x()
            for i, (cx, cw) in enumerate(theme.log_cols(self.table_w())):
                key = LedgerView.SORT_COLS.get(i)
                if key and cx <= x < cx + cw:
                    self._on_sort(key)
                    break
        super().mouseReleaseEvent(event)
