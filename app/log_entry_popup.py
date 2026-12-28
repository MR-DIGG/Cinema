"""The log entry popup — what a ``Logged`` press raises, in its two states.

``LAYOUT.md`` §9.7, *The Logged control and the log entry popup*.  It is a
modal surface drawn over the main window, the way ``ConfirmPanel`` is drawn
over Settings and for the same reason: §6 records that no OS-drawn surface
appears anywhere in this program, and a ``QDialog`` here would be the first.

**This is not §17's Log page, and the names keep them apart.**  §17 designs a
whole page — a ledger, a rewatch readout and an editor with a 180 px hero and
five 60 px diamonds — in ``app/log_page.py``, over a ``user_log.db`` that
``app/user_log.py`` will own.  This module is the *popup* on the highlight
band: same two values, a tenth of the surface, and it answers the question
§17.6 ends on — how a title reaches the log from where the user is looking at
it.  Its tokens are ``theme.py`` §8.11's ``LOG_POPUP_*``; §17.4's page takes
§8.12's ``LOG_*``.

**This module records, as of 2026-08-24** (§19.3, §19.4).  It used to say
*nothing in this module records anything*, and it was true: ``user_log.db`` did
not exist, ``LOG`` dismissed the popup exactly the way ``CLOSE`` did, and one
module constant — ``STUB_HAS_ENTRY`` — was the entire state model.

**Both stubs are gone, and the way they went is worth recording.**  This
docstring promised that when the store landed, *"every reader of it is a line
to delete, not code to rewrite"*.  There were four readers — this module,
``main_window.py``, ``tiles.py`` and one smoke check that monkey-patched the
constant — and three of them were one line each.  The fourth was the check,
which did not survive the deletion and was rewritten against a real entry,
which is the better test anyway.  A name that exists only in order to be
deleted is a pattern that worked; §16.9 records it as one.

The two values were already spelled §17.1's way — ``star_halves`` 1–10 and
``enjoyment_score`` 1–3 — so nothing had to be renamed on the way into the
schema that now holds them, which is the §16 rule doing its job before there
was a table to get it wrong in.

Two states, one panel, and the geometry is identical in both (`theme.py`
§8.11 asserts it): the header is 18 in ``NEW`` and 44 in ``VIEW`` and the field
gives back exactly what the header takes, so the surface cannot shift under the
cursor when the panel changes state.  The 44 was ``SHAPE_ICON``'s number,
because the header used to hold an edit diamond; the diamond went with the
read-only state (``LogEntryPopup``'s own docstring has why) and the number
stayed, because it is a ``T_SECTION`` line's height too and moving it would
move the field.

The controls it owns — the rating, the enjoyment segment and the edit diamond —
live here rather than in ``widgets.py`` because §16.0 keeps a screen's own
controls with the screen.  **``EditDiamondButton`` is still one of them even
though this panel no longer builds one**: §17.6's entry band does, and it needs
the gate for a reason this popup does not have — a page whose primary act is
scrolling three thousand rows, where a stray wheel over a live rating is a
hazard against the one file nothing can rebuild.  ``EntryRating`` takes its
mark size as an argument for the same kind of reason: §17.4's editor draws the
same value at 60, and one control drawn twice is better than two controls that
can disagree about what half a diamond means.
"""

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QPainter,
                           QPainterPath, QPen, QPolygonF)
from PySide6.QtWidgets import QPlainTextEdit, QWidget

from . import theme
from .widgets import (FacetButton, HexButton, TextAction, diamond, draw_text,
                      font_for, hexagon, panel, shape_region)

# **``STUB_HAS_ENTRY`` and ``STUB_LOG_INDEX`` were here and are deleted** —
# 2026-08-24, §19.3.  The first was the god switch every ``Logged`` mark in the
# app read (``False``, for every title on both pages); the second was the 128
# every popup header printed.  Both are struck in §16.9.  ``UserLog.entry`` and
# ``UserLog.next_log_index`` are what answer now, and a title is what the
# question is asked about.

#: Blur, Escape, ``CLOSE``, or this long after the last keystroke — and
#: **``EntryBand``'s own interval, not a second opinion about it**.  Two
#: surfaces writing one field must not disagree about when (§19.4).
PROSE_COMMIT_MS = 800


# ================================================================== the glyphs
# The enjoyment mark is the *nod* — down, level, up — chosen on 2026-08-23 out
# of ten drawn at size.  It is three strokes and no picture, which is what
# makes it survive at ``LOG_POPUP_ENJOY_GLYPH`` 22 where a metaphor does not,
# and it encodes a DIRECTION: the rating beside it is already an amount, and
# two amounts in one row would read as one scale measured twice.
#
# Drawn from the §4 line vocabulary at the stroke ``HOME_GLYPH_W`` sets, so
# nothing here invents a weight.  The coordinates are the specimen plate's own
# 24-unit sheet scaled to ``g``; keeping the sheet means a future mark can be
# swapped in by replacing three paths and nothing else.

def _nod(p: QPainter, cx: float, cy: float, g: float, level: int,
         ink: QColor) -> None:
    """One enjoyment mark.  ``level`` is 1 (down), 2 (level) or 3 (up)."""
    k = g / 24.0
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(ink, theme.HOME_GLYPH_W, Qt.SolidLine, Qt.FlatCap,
                  Qt.MiterJoin))
    if level == 2:
        p.drawLine(QPointF(cx - 7 * k, cy + 0.5 * k),
                   QPointF(cx + 7 * k, cy + 0.5 * k))
        return
    dy = 1 if level == 1 else -1
    p.drawPolyline(QPolygonF([
        QPointF(cx - 7 * k, cy - 3 * k * dy),
        QPointF(cx, cy + 4 * k * dy),
        QPointF(cx + 7 * k, cy - 3 * k * dy),
    ]))


def _pencil(p: QPainter, cx: float, cy: float, g: float, ink: QColor) -> None:
    """The edit mark: a straight-edged nib, no curves.

    The app's other seven glyphs are all built out of the §4 family, and a
    pencil is the one shape that has no member to borrow — so it is drawn as a
    quadrilateral with a mitred nib rather than as a rounded outline, which is
    what keeps it in the same hand as ``play`` and ``rewind``.
    """
    k = g / 24.0
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(ink, theme.HOME_GLYPH_W, Qt.SolidLine, Qt.FlatCap,
                  Qt.MiterJoin))
    def q(x, y):
        return QPointF(cx + (x - 12) * k, cy + (y - 12) * k)
    p.drawPolygon(QPolygonF([q(4.5, 19.5), q(5.6, 15.4), q(15.9, 5.1),
                             q(18.9, 8.1), q(8.6, 18.4)]))
    p.drawLine(q(14.2, 6.8), q(17.2, 9.8))


# ================================================================== the rating

class EntryRating(QWidget):
    """Five diamonds, half increments — the entry's rating.

    **Diamonds and not stars.**  §4 enumerates three shapes and a star would be
    a fourth; a diamond is also symmetric about its own vertical axis, so half
    of one is a triangle with the same two edges and the half increment is the
    shape's own geometry rather than a mask.  The cost is that the diamond now
    carries a third meaning in the app, and it is context that resolves it —
    five of them, in a row, accent-filled, in an action row — never shape.

    Painted at ``LOG_POPUP_RATING_MARK`` 22 in a ``HIT_MIN`` 44 widget that is
    masked to the five diamonds, so the ground around them is not the control.

    The value is held in **half steps, 1–10**, so that a half is an integer and
    nothing in the eventual store has to round.  0 is unrated, which is a real
    value and not a missing one: an entry may be logged with no rating at all.
    """

    star_halves_changed = Signal(int)    # 0 unrated, else 1–10

    def __init__(self, parent=None, mark: int = None, gap: int = None):
        super().__init__(parent)
        self._value = 0
        self._preview = 0                # what hover is offering, 0 for none
        self._cleared_stop = 0           # the stop a press just cleared
        self._read_only = False
        self._mark = mark or theme.LOG_POPUP_RATING_MARK
        self._gap = theme.LOG_POPUP_RATING_GAP if gap is None else gap
        count = theme.LOG_POPUP_RATING_COUNT
        self.setFixedSize(count * self._mark + (count - 1) * self._gap,
                          max(theme.HIT_MIN, self._mark))
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)

    # -------------------------------------------------------------- the value
    def star_halves(self) -> int:
        return self._value

    def set_star_halves(self, half_steps: int):
        v = max(0, min(2 * theme.LOG_POPUP_RATING_COUNT, int(half_steps)))
        if v != self._value:
            self._value = v
            self.star_halves_changed.emit(v)
        self.update()

    def clear(self):
        """Back to unrated — what the ``Clear rating`` action presses."""
        self._preview = 0
        self.set_star_halves(0)

    def set_read_only(self, on: bool):
        self._read_only = bool(on)
        self._preview = 0
        self._cleared_stop = 0
        self.setCursor(Qt.ArrowCursor if on else Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus if on else Qt.StrongFocus)
        self.update()

    # --------------------------------------------------------- hit and stroke
    def _pitch(self) -> float:
        return self._mark + self._gap

    def stop_at(self, x: float) -> int:
        """The half-step value at ``x``: each mark is split at its own centre.

        Only ever asked about a point on a diamond — the mask keeps the mouse
        off everything else.
        """
        pitch = self._pitch()
        i = max(0, min(theme.LOG_POPUP_RATING_COUNT - 1, int(x // pitch)))
        local = x - i * pitch
        half = local < self._mark / 2.0
        return i * 2 + (1 if half else 2)

    def mark_rect(self, i: int) -> QRectF:
        m = self._mark
        return QRectF(i * self._pitch(), (self.height() - m) / 2.0, m, m)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setMask(shape_region(self.rect(), [
            diamond(self.mark_rect(i).adjusted(-1, -1, 1, 1))
            for i in range(theme.LOG_POPUP_RATING_COUNT)]))

    def mouseMoveEvent(self, event):
        if self._read_only:
            return
        stop = self.stop_at(event.position().x())
        # A stop that was just cleared offers nothing until the pointer has
        # left it: the preview would fill the marks straight back in, and the
        # clear would look as if it had not happened.
        if stop != self._cleared_stop:
            self._cleared_stop = 0
            self._preview = stop
        self.update()

    def leaveEvent(self, event):
        self._preview = 0
        self._cleared_stop = 0
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if self._read_only or event.button() != Qt.LeftButton:
            return
        stop = self.stop_at(event.position().x())
        # Pressing the stop already held clears it: the row has to be able to
        # go back to unrated, and a control that can only ever be set is a
        # trap.  The surfaces that own this row say the same thing in words,
        # with a ``Clear rating`` action under it.
        clearing = stop == self._value
        self._cleared_stop = stop if clearing else 0
        self._preview = 0
        self.set_star_halves(0 if clearing else stop)

    def keyPressEvent(self, event):
        if self._read_only:
            return super().keyPressEvent(event)
        if event.key() == Qt.Key_Left:
            self.set_star_halves(self._value - 1)
        elif event.key() == Qt.Key_Right:
            self.set_star_halves(self._value + 1)
        elif event.key() == Qt.Key_Home:
            self.set_star_halves(0)
        else:
            return super().keyPressEvent(event)
        event.accept()

    # ------------------------------------------------------------------ paint
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        shown = self._preview or self._value
        for i in range(theme.LOG_POPUP_RATING_COUNT):
            box = self.mark_rect(i)
            poly = diamond(box)
            filled = shown - i * 2                     # 2 whole, 1 half, ≤0 none
            if filled >= 1:
                clip = QRectF(box)
                if filled == 1:
                    clip.setWidth(box.width() / 2.0)   # the left triangle
                path = QPainterPath()
                path.addPolygon(poly)
                p.save()
                p.setClipRect(clip)
                p.fillPath(path, QBrush(QColor(theme.ACCENT_BASE)))
                p.restore()
            if filled < 2:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.BORDER_W))
                p.drawPolygon(poly)
        p.end()


# =============================================================== the enjoyment

class EntryEnjoymentSegment(QWidget):
    """Three cells in one hexagon — down, level, up.

    One control and not three buttons: three loose marks beside five loose
    diamonds is two rows of marks in a 48 px band, and the shell is what says
    *these three are one question*.  It is the app's own pill shape subdivided,
    which keeps it in §4 without inventing a container.

    The cell is ``LOG_POPUP_ENJOY_CELL`` 52 wide — clear of ``HIT_MIN`` — but
    the outer two lose ground to the hexagon's 20 px notch at their far ends,
    the same way ``SRC_STEP`` splits the source toggle.

    ``level`` is 1–3, or 0 for nothing chosen, which is a real value: an entry
    may be logged with no enjoyment on it.
    """

    enjoyment_score_changed = Signal(int)   # 0 none, 1 down, 2 level, 3 up

    def __init__(self, parent=None):
        super().__init__(parent)
        self._level = 0
        self._hover = 0
        self._read_only = False
        self.setFixedSize(theme.LOG_POPUP_ENJOY_W, theme.SHAPE_ACTION)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)

    def enjoyment_score(self) -> int:
        return self._level

    def set_enjoyment_score(self, score: int):
        v = max(0, min(3, int(score)))
        if v != self._level:
            self._level = v
            self.enjoyment_score_changed.emit(v)
        self.update()

    def set_read_only(self, on: bool):
        self._read_only = bool(on)
        self._hover = 0
        self.setCursor(Qt.ArrowCursor if on else Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus if on else Qt.StrongFocus)
        self.update()

    def cell_at(self, x: float) -> int:
        return max(1, min(3, int(x // theme.LOG_POPUP_ENJOY_CELL) + 1))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setMask(shape_region(self.rect(),
                                  (hexagon(QRectF(self.rect())),)))

    def mouseMoveEvent(self, event):
        if self._read_only:
            return
        self._hover = self.cell_at(event.position().x())
        self.update()

    def leaveEvent(self, event):
        self._hover = 0
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if self._read_only or event.button() != Qt.LeftButton:
            return
        cell = self.cell_at(event.position().x())
        self.set_enjoyment_score(0 if cell == self._level else cell)

    def keyPressEvent(self, event):
        if self._read_only:
            return super().keyPressEvent(event)
        if event.key() == Qt.Key_Left:
            self.set_enjoyment_score(max(1, self._level - 1))
        elif event.key() == Qt.Key_Right:
            self.set_enjoyment_score(min(3, self._level + 1) if self._level else 1)
        elif event.key() == Qt.Key_Home:
            self.set_enjoyment_score(0)
        else:
            return super().keyPressEvent(event)
        event.accept()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        shell = hexagon(QRectF(self.rect()), theme.HEX_NOTCH,
                        theme.BORDER_W / 2)
        path = QPainterPath()
        path.addPolygon(shell)

        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
        p.drawPolygon(shell)

        cell_w = theme.LOG_POPUP_ENJOY_CELL
        p.save()
        p.setClipPath(path)
        for i in (1, 2, 3):
            box = QRectF((i - 1) * cell_w, 0, cell_w, self.height())
            if i == self._level:
                p.fillRect(box, QColor(theme.ACCENT_BASE))
            elif i == self._hover:
                p.fillRect(box, QColor(theme.SURFACE_CONTROL_HOVER))
        # The two dividers, and the one difference the read-only state makes to
        # this control: with nothing pressable the cells stop being cells, so
        # the shell holds one lit mark instead of three seats.
        if not self._read_only:
            p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.RULE_W))
            for i in (1, 2):
                x = i * cell_w
                p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
        p.restore()

        for i in (1, 2, 3):
            if i == self._level:
                ink = QColor(theme.TEXT_ON_ACCENT)
            elif i == self._hover:
                ink = QColor(theme.ACCENT_BASE)
            elif self._read_only:
                ink = QColor(*theme.LINE_TRACK_RGBA)
            else:
                ink = QColor(theme.TEXT_SECONDARY)
            _nod(p, (i - 0.5) * cell_w, self.height() / 2.0,
                 theme.LOG_POPUP_ENJOY_GLYPH, i, ink)
        p.end()


# ============================================================== the edit entry

class EditDiamondButton(FacetButton):
    """``SHAPE_ICON`` 44 with the pencil — the only way out of the read state.

    A diamond and not a text action because it sits in a header rather than in
    a row of prose, and ``IconDiamondButton``'s chevrons already establish that
    a 44 diamond at the edge of a composition is a control.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(theme.SHAPE_ICON, theme.SHAPE_ICON)

    def click_shapes(self):
        return (diamond(QRectF(self.rect())),)

    def paint_body(self, p: QPainter):
        box = QRectF(self.rect())
        p.setPen(self.surface_pen())
        p.setBrush(self.surface_brush())
        p.drawPolygon(diamond(box, self.body_inset()))
        _pencil(p, box.center().x(), box.center().y(),
                theme.LOG_POPUP_EDIT_GLYPH, self.ink())


# ================================================================== the panel

class LogEntryPopup(QWidget):
    """The modal surface itself — scrim, one 520 × 256 panel, two states.

    **It records, as of 2026-08-24** (§19.4).  This class used to hold a draft
    string that died with the process and a ``LOG`` button wired straight to
    ``closed`` — ``LOG`` and ``CLOSE`` were one action with two words on them.
    It now holds a ``LogEntry`` or ``None`` and writes through ``UserLog``.

    **A bug that had nothing to do with the log was fixed on the way in, and it
    was live.**  ``MainWindow`` builds this once and reuses it, and ``open_on``
    reset nothing: open title A, set four stars, type a paragraph, close, open
    title B — and B showed A's rating, A's nod and A's prose.  There was no
    per-title state in the widget at all.  The stub header is what hid it,
    because every title already looked identical.  ``open_on`` now resets all
    three from the entry it is handed.

    **When a write happens, and the rule that decides it.**  §17.6's band has
    no Save and commits on change; this panel has a ``LOG`` button, which is a
    Save, and two surfaces for one field must not disagree about when a write
    happens.  The reading that holds: **``LOG`` is the create, and only the
    create.**  It belongs to ``NEW``, the state a title with no entry opens in,
    and nothing is written until it is pressed — so an abandoned popup burns no
    ``log_index``, which is §17.6's own promise about a number that is never
    reused.  Once an entry exists the panel is in ``VIEW``, every control
    commits on change exactly as the band's do, and ``CLOSE`` is a dismissal.

    **``VIEW`` is editable, and that is why there is no edit diamond here.**
    ``self.edit.clicked`` used to do ``set_state(self.NEW)`` — and ``NEW`` is
    the state that shows ``LOG``, while ``UserLog.add_entry`` **refuses a title
    that already has an entry and returns ``None``**.  So an existing entry was
    one click from a panel whose only button wrote nothing, said nothing and
    closed: the exact silent no-op §19.8 exists to catch.  §19.4 offered two
    ways out — a third, editable ``VIEW`` state beside the read-only one, or
    two states with ``VIEW`` editable outright — and named the second as the
    smaller change unless the header needed the distinction.  It does not: the
    headers say *no entry yet* against *entry #n*, which is true either way.
    So the read-only state and its diamond are gone, the marks and the field
    are live in both, and ``EditDiamondButton`` stays in this module for
    §17.6's band, which does need the gate and gives its own reason for it.

    **``add_entry`` returning ``None`` is surfaced, never swallowed.**  The
    header's small right-hand slot says so.  §2 still has no error role and
    this is the sixth feature to want one; inventing a second accent for a
    520 px popup is the worse trade, which is the call Window 6's status line
    already made.

    Escape and the scrim dismiss, which is the same pair that closes the
    confirm panel and a flyout.
    """

    NEW, VIEW = 0, 1

    closed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self._state = self.NEW
        self._media_id = ""
        self._title = ""
        self._index = 0
        #: The entry this panel is showing, or ``None`` in ``NEW``.  It is the
        #: same boolean the band's mark draws itself from, so the two cannot
        #: disagree about whether a title has been written about.
        self._entry = None
        self._log = None
        self._account = ""
        #: What a refused write left behind, painted in the header's small
        #: slot.  Cleared on every open and on the next successful write.
        self._notice = ""
        #: Set while ``open_on`` is filling the controls.  ``set_star_halves``
        #: emits on change, and without this a panel being *filled* from an
        #: entry would write every value straight back to the file.
        self._filling = False

        self.field = QPlainTextEdit(self)
        self.field.setFrameShape(QPlainTextEdit.NoFrame)
        self.field.setFont(font_for(theme.T_BODY))
        self.field.setPlaceholderText("Write it down while it's fresh.")
        self.field.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # Qt puts a 4 px margin inside a QPlainTextEdit's document, which
        # is enough to push the entry off the title's left edge — the
        # panel's columns are exact and this is the one place a widget
        # would have added its own inset.
        self.field.document().setDocumentMargin(0)
        self.field.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # The field is text over a hairline and never a box — §4 spends the
        # design's one rectangle on the tile thumbnail, and ``AccountNameField``
        # made the same call for the same reason.  The rule under it is painted
        # by this panel, not by the widget, so it can span the content width
        # rather than the text's.
        self.field.setStyleSheet(
            "QPlainTextEdit { background: transparent; border: none;"
            " color: %s; }" % theme.TEXT_PRIMARY)
        self.field.textChanged.connect(self._on_typed)

        self.rating = EntryRating(self)
        self.clear_rating = TextAction("Clear rating", self)
        self.clear_rating.clicked.connect(self.rating.clear)
        self.clear_rating.hide()
        self.enjoyment = EntryEnjoymentSegment(self)
        self.commit = HexButton("Log", None, theme.LOG_POPUP_BTN_W,
                                theme.SHAPE_ACTION, self, accent=True)
        self.dismiss = HexButton("Close", None, theme.LOG_POPUP_BTN_W,
                                 theme.SHAPE_ACTION, self)

        # **``enjoyment_score_changed`` had never once been received** — it was
        # emitted and connected nowhere in the whole program (§19.4).
        self.rating.star_halves_changed.connect(self._on_rating)
        self.enjoyment.enjoyment_score_changed.connect(self._on_enjoyment)
        self.commit.clicked.connect(self._on_log)
        self.dismiss.clicked.connect(self._on_close)

        # Prose on a debounce, never per keystroke — ``EntryBand``'s own clock
        # and its own 800 ms, because two surfaces writing one field must not
        # disagree about when (§19.4).
        self._prose_clock = QTimer(self)
        self._prose_clock.setSingleShot(True)
        self._prose_clock.setInterval(PROSE_COMMIT_MS)
        self._prose_clock.timeout.connect(self.commit_prose)

    # ------------------------------------------------------------------- data
    def set_log(self, log, account_id: str):
        """The store, and whose it is — ``EntryBand.set_log``'s signature.

        The surface calls ``UserLog`` **directly** and repaints from
        ``log_changed`` coming back, which is what §10.4's P36 already records
        for the Log page's own band: the rule is that a control never repaints
        from its own click, not that every write must be relayed through
        ``MainWindow``.
        """
        self._log = log
        self._account = str(account_id or "")

    def media_id(self) -> str:
        return self._media_id

    def state(self) -> int:
        return self._state

    def entry(self):
        return self._entry

    def notice(self) -> str:
        return self._notice

    def draft(self) -> str:
        return self.field.toPlainText()

    def open_on(self, media_id: str, entry=None, next_index: int = 1,
                title: str = ""):
        """Fill the panel for one title, from that title's own entry.

        **Every value is reset here, and that is the fix rather than a
        detail.**  This panel is built once and reused, so anything left
        unreset is the previous title's — which is what B's one-line call site
        change would otherwise have made visible on the second title anyone
        opened.

        The state comes from ``entry is not None``: the same boolean
        ``LoggedButton`` draws its fill from, so the mark in the band and the
        panel it raises can never disagree.
        """
        self._media_id = str(media_id or "")
        self._title = str(title or "")
        self._entry = entry
        self._notice = ""
        self._index = (int(entry.log_index) if entry is not None
                       else int(next_index or 1))
        self._filling = True
        try:
            self.rating.set_star_halves(
                int(getattr(entry, "star_halves", 0) or 0) if entry else 0)
            self.enjoyment.set_enjoyment_score(
                int(getattr(entry, "enjoyment_score", 0) or 0) if entry else 0)
            self.field.setPlainText(
                getattr(entry, "log_text", "") if entry else "")
        finally:
            self._filling = False
        self.set_state(self.VIEW if entry is not None else self.NEW)

    def set_state(self, state: int):
        """Which of the two the panel is in.

        Both are editable — see the class docstring for why the read-only one
        went — so this chooses the header, the field's height and which of the
        two buttons is shown, and nothing about whether a control can be
        touched.
        """
        self._state = state
        creating = state == self.NEW
        self.commit.setVisible(creating)
        self.dismiss.setVisible(not creating)
        self._layout_panel()
        self.field.setFocus()
        self.update()

    def _on_typed(self):
        # Only an existing entry commits as you type.  In ``NEW`` the words
        # are held until ``LOG``, which is what stops a mis-click allocating an
        # ordinal that can never be reused (§17.1).
        if not self._filling and self._entry is not None:
            self._prose_clock.start()

    # ---------------------------------------------------------------- writing
    def _writable(self) -> bool:
        return (self._log is not None and self._account
                and self._entry is not None and not self._filling)

    def _on_rating(self, halves: int):
        self.clear_rating.setVisible(halves > 0)
        self.update()
        if not self._writable():
            return
        self._after(self._log.set_star_halves(self._account,
                                              self._entry.media_id, halves))

    def _on_enjoyment(self, score: int):
        if not self._writable():
            return
        self._after(self._log.set_enjoyment_score(self._account,
                                                  self._entry.media_id, score))

    def commit_prose(self):
        """Blur, Escape, ``CLOSE``, or 800 ms after the last keystroke."""
        self._prose_clock.stop()
        if not self._writable():
            return
        self._after(self._log.set_log_text(self._account,
                                           self._entry.media_id,
                                           self.field.toPlainText()))

    def _after(self, ok: bool):
        """Re-read the entry, or say why not.

        The panel repaints from what the file now holds — §10.4 — so a refused
        write leaves the controls showing what was stored rather than what was
        attempted.  A refusal is **surfaced**: ``UserLog._exec`` returns False
        for a row another instance deleted, and silence there is the failure
        §17.2 spent a review finding.
        """
        if ok:
            self._notice = ""
            if self._log is not None:
                self._entry = self._log.entry(self._account, self._media_id)
        else:
            self._notice = "Not saved"
            self._refill_from_entry()
        self.update()

    def _refill_from_entry(self):
        entry = self._entry
        self._filling = True
        try:
            self.rating.set_star_halves(
                int(getattr(entry, "star_halves", 0) or 0) if entry else 0)
            self.enjoyment.set_enjoyment_score(
                int(getattr(entry, "enjoyment_score", 0) or 0) if entry else 0)
        finally:
            self._filling = False

    def _on_close(self):
        """``CLOSE`` is a dismissal — and a dismissal still saves the words.

        There is no Save on this panel for an existing entry (§17.2's rule),
        so the words in the box are the entry's; leaving without committing
        them would make the button a discard wearing the wrong label.
        """
        self.commit_prose()
        self.closed.emit()

    def _on_log(self):
        """``LOG`` — the create, and only the create.

        **``add_entry`` returns ``None`` on a title that already has an entry**,
        and following the rule naively is how this button ships as a silent
        no-op (§19.4).  It cannot happen from here, because a title with an
        entry opens in ``VIEW`` where this button is not shown — but the
        refusal is surfaced anyway rather than trusted away: ``None`` also
        means the log is unavailable or the write failed, and those are real.
        """
        if self._log is None or not self._account or not self._media_id:
            self._notice = "No log"
            self.update()
            return
        self._prose_clock.stop()
        entry = self._log.add_entry(
            self._account, self._media_id,
            self._title or self._media_id,
            star_halves=self.rating.star_halves() or None,
            enjoyment_score=self.enjoyment.enjoyment_score() or None,
            log_text=self.field.toPlainText())
        if entry is None:
            # Already logged, or the write failed.  Either way the panel says
            # so and stays open — a button that closes on a refusal is
            # indistinguishable from one that worked.
            existing = self._log.entry(self._account, self._media_id)
            if existing is not None:
                self.open_on(self._media_id, existing, title=self._title)
                self._notice = "Already logged"
            else:
                self._notice = "Not saved"
            self.update()
            return
        self.open_on(self._media_id, entry, title=self._title)

    # ----------------------------------------------------------------- layout
    def panel_rect(self) -> QRectF:
        return QRectF((self.width() - theme.LOG_POPUP_W) / 2.0,
                      (self.height() - theme.LOG_POPUP_H) / 2.0,
                      theme.LOG_POPUP_W, theme.LOG_POPUP_H)

    def head_h(self) -> int:
        return (theme.LOG_POPUP_HEAD_NEW if self._state == self.NEW
                else theme.LOG_POPUP_HEAD_VIEW)

    def field_h(self) -> int:
        return (theme.LOG_POPUP_FIELD_NEW if self._state == self.NEW
                else theme.LOG_POPUP_FIELD_VIEW)

    def field_rect(self) -> QRectF:
        r = self.panel_rect()
        return QRectF(r.left() + theme.LOG_POPUP_PAD,
                      r.top() + theme.LOG_POPUP_PAD + self.head_h() + theme.SP_L,
                      theme.LOG_POPUP_CONTENT_W, self.field_h())

    def _rating_foot_y(self) -> int:
        """The line under the marks: ``Clear rating``, or that there is none."""
        return round(self.rating.y() + self.rating.mark_rect(0).bottom()
                     + theme.SP_S)

    def _layout_panel(self):
        r = self.panel_rect()
        left = round(r.left() + theme.LOG_POPUP_PAD)
        f = self.field_rect()
        # The rule sits at the field's foot, so the text box stops short of it.
        self.field.setGeometry(round(f.left()), round(f.top()),
                               round(f.width()),
                               round(f.height() - theme.SP_HAIR
                                     - theme.RULE_W))
        row_y = round(r.bottom() - theme.LOG_POPUP_PAD - theme.SHAPE_ACTION)
        self.rating.move(left, row_y + (theme.SHAPE_ACTION
                                        - self.rating.height()) // 2)
        self.clear_rating.move(left, self._rating_foot_y())
        right = round(r.right() - theme.LOG_POPUP_PAD)
        self.commit.move(right - theme.LOG_POPUP_BTN_W, row_y)
        self.dismiss.move(right - theme.LOG_POPUP_BTN_W, row_y)
        self.enjoyment.move(
            right - theme.LOG_POPUP_BTN_W - theme.SP_M - theme.LOG_POPUP_ENJOY_W,
            row_y)
        # ``self.edit`` was placed here, at the header's right edge.  It went
        # with the read-only state (see the class docstring).
        # ``LOG_POPUP_HEAD_VIEW`` 44 stays what it is: it is ``SHAPE_ICON``'s
        # number by origin and a ``T_SECTION`` line's by use, the two sums
        # ``theme.py`` §8.11 asserts still close, and shrinking it would move
        # the field — which is the one thing this geometry exists to prevent.

    def resizeEvent(self, event):
        self._layout_panel()
        super().resizeEvent(event)

    # ------------------------------------------------------------------ paint
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(*theme.CONFIRM_SCRIM))
        r = self.panel_rect()
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.drawPolygon(panel(r))

        # Films and shows are numbered separately, so a show's number says so.
        label = "%s #%d" % ("TV entry" if getattr(self._log, "kind", "") == "tv"
                            else "Entry", self._index)
        head = QRectF(r.left() + theme.LOG_POPUP_PAD,
                      r.top() + theme.LOG_POPUP_PAD,
                      theme.LOG_POPUP_CONTENT_W, self.head_h())
        if self._state == self.NEW:
            # **The app's one italic**, and §5 has no role for it: the state
            # label is drawn at T_SECTION's size and weight, roman turned
            # italic and left in sentence case.  It is the only thing
            # separating this header from the recorded one, and it is an open
            # question whether §5 grows a tenth role or this becomes uppercase
            # like every other label in the program (§9.7).
            f = font_for(theme.T_SECTION)
            f.setItalic(True)
            p.setFont(f)
            p.setPen(QPen(QColor(theme.TEXT_PRIMARY)))
            p.drawText(head, int(Qt.AlignLeft | Qt.AlignVCenter), "New entry")
        else:
            draw_text(p, head, label, theme.T_SECTION, theme.TEXT_PRIMARY,
                      Qt.AlignLeft | Qt.AlignVCenter)

        # The header's small right-hand slot.  It carries the ordinal — the
        # number this entry HAS in ``VIEW``, and the one it WOULD take in
        # ``NEW`` — and it is where a refused write says so, because §2 has no
        # error role and this panel has no other line of text (§19.4).  Not a
        # second accent: Window 6 made the same call for the same reason.
        note = self._notice or (label if self._state == self.NEW else "")
        if note:
            draw_text(p, head, note, theme.T_MICRO,
                      theme.TEXT_PRIMARY if self._notice
                      else theme.TEXT_SECONDARY,
                      Qt.AlignRight | Qt.AlignVCenter)

        # Said in words because five empty marks read as a question not yet
        # answered, and an entry with no rating is a finished one.
        if not self.rating.star_halves():
            draw_text(p, QRectF(self.rating.x(), self._rating_foot_y(),
                                self.rating.width(), theme.RAIL_HEAD_H),
                      "No rating", theme.T_MICRO, theme.TEXT_SECONDARY,
                      Qt.AlignLeft | Qt.AlignVCenter)

        # The field's rule, in **both** states — the field is live in both now,
        # and ``TextAction``'s mark for "this can be acted on" would be a lie
        # by omission on a box you can type in.  Accent while it has focus,
        # ``LINE_CONTROL`` at rest.
        f_rect = self.field_rect()
        p.fillRect(QRectF(f_rect.left(), f_rect.bottom() - theme.RULE_W,
                          f_rect.width(), theme.RULE_W),
                   QColor(theme.ACCENT_BASE) if self.field.hasFocus()
                   else QColor(*theme.LINE_CONTROL_RGBA))
        p.end()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            # Escape is a dismissal, not a discard: what is typed into an
            # existing entry is committed on the way out, exactly as blur and
            # the clock commit it.  ``EntryBand`` spells the same three.
            self.commit_prose()
            self.closed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        # The scrim dismisses; the panel itself does not.
        if not panel(self.panel_rect()).containsPoint(
                QPointF(event.position()), Qt.OddEvenFill):
            self.closed.emit()
            event.accept()
            return
        super().mousePressEvent(event)
