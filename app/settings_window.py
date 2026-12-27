"""The settings window — a genuine top-level window, and now a navigable one.

It is deliberately non-modal so the home page stays usable while it is open,
and it is created once and re-raised on subsequent presses rather than
spawning duplicates.

**Seven screens in a ``QStackedWidget``**, mirroring the main window's page
swap — ``LAYOUT.md`` §11.  What the window itself owns is the stack, the
confirm panel and the signals that leave it; every screen places its own
children.

**Why the root is rows and not hexagon pills.**  ``HexButton`` centres a glyph
and a label inside a fixed width, so four pills would need four new glyphs —
and there is no honest icon for "Swap Acc".  Four invented glyphs are four
chances to be arbitrary in an app with six glyphs where every one of them is
doing real work.  Four pills stacked also read as a *toolbar*; a settings root is a
list of destinations, and the interaction it most resembles is already built,
in the four Explore dropdowns.  So the rows borrow ``FlyoutMenu``'s metrics
through ``widgets.paint_row`` and none of its surface: §5 settled that this
window carries no raised surface at all, so the rows sit on ``SURFACE_PAGE``.

**The three navigation kinds are told apart by the indicator**, never by
colour — a red Close App would be the app's second accent, and §2 says that is
where a screen stops reading as one system.  Close App is unmarked *and*
somewhere else: the stretch above the foot is what puts it there.

Nothing here is in a Qt layout except the stack itself.  This window resizes,
unlike the two pages, so each screen re-lays out from one method.
"""

from PySide6.QtCore import Qt, QPointF, QRectF, Signal
from PySide6.QtGui import (QBrush, QColor, QFontMetricsF, QPainter,
                           QPainterPath, QPen)
from PySide6.QtWidgets import QLineEdit, QStackedWidget, QWidget

from . import stills, theme, wash
from .add_screenshot_window import AddScreenshotWindow
from .library import RailItem
from .reposition_still_window import RepositionStillWindow
from .preferences import (PLAYBACK_SETTINGS, Preferences, platform_note,
                          playback_label)
from .profile import ACCOUNT_NAME_MAX, MediaRef, UserProfile
from .widgets import (FacetButton, FlyoutMenu, HexButton, SettingsRow,
                      TextAction, TitleSuggestionMenu, diamond, draw_glyph,
                      draw_text, font_for, hexagon, paint_row, panel, sheets,
                      text_width, triangle)


# ``SettingsRow`` MOVED to ``widgets.py`` when Manage Data's fifth band became
# its second user (§11.4.11) — FlyoutMenu's rule, and `paint_row`'s: a control
# on two surfaces lives in `widgets.py`, because the alternative is a second
# copy of the row painter and the two only ever drift apart.  It is imported
# under its own name, so every `settings_window.SettingsRow` still resolves.

# ============================================================== the back mark

class BackButton(FacetButton):
    """The root's triangle, mirrored and made pressable.

    One control, two directions: a right triangle on a row takes you in, a left
    triangle on a title brings you back.  It sits inside the header band every
    screen already spends 49 px on, so no screen loses content height to its
    own navigation.

    The drawn mark is ``SET_INDICATOR`` — 10 × 14 — but the widget is
    ``HIT_MIN`` square, because §4 says nothing interactive may be smaller.
    The extra area bleeds into the window padding, which is empty.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(theme.HIT_MIN, theme.HIT_MIN)
        self.setAccessibleName("Back")

    def paint_body(self, p: QPainter):
        box = QRectF(self.rect())
        tw, th = theme.SET_INDICATOR
        ink = QColor(theme.ACCENT_BASE if self.hot else theme.TEXT_SECONDARY)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(ink))
        p.drawPolygon(triangle(box.center().x(), box.center().y(), tw, th, "left"))
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(triangle(box.center().x(), box.center().y(),
                                   tw + 8, th + 8, "left"))


# ============================================================== the name field

class AccountNameField(QWidget):
    """The account's name, edited where it is displayed.

    **A live field rather than a rename mode.**  The alternative — a name that
    is painted text until you press something, and a field afterwards — needs a
    control to enter the mode and another to leave it, and both would be the
    only such controls in the app.  Clicking the name and typing is the whole
    interaction, which is what was asked for.

    That leaves the affordance to be drawn, because a bare ``QLineEdit`` with no
    frame is indistinguishable from a label.  It gets the mark ``TextAction``
    already uses for "this can be acted on": an ``UNDERLINE_W`` rule, accent
    while hot and ``LINE_TRACK`` at rest.  Not a box — §4 spends the design's
    one rectangle on the tile thumbnail.

    Escape reverts to the last committed name and hands the key back, so the
    second Escape closes the screen the way it does everywhere else.

    It lives in this module and not in ``widgets.py`` because §16.0 keeps a
    screen's own controls with the screen, and nothing else in the app edits
    text in place.
    """

    #: What the field shows when an account has never been renamed.  It is
    #: deliberately **not** ``Account 001``: the micro label directly above it
    #: already says that, and a screen with one fact on it must not spend its
    #: largest text repeating its smallest.  The swap list is the other way
    #: round — there the number is all a row has, so ``display_name()`` supplies
    #: it there and this supplies nothing here.
    UNNAMED = "Unnamed"

    name_committed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._committed = ""

        self.edit = QLineEdit(self)
        self.edit.setFrame(False)
        self.edit.setFont(font_for(theme.T_DISPLAY))
        # **The line box is measured, not taken from the role.**  ``T_DISPLAY``'s
        # leading is 1.04, so the role says a 40 px line is 42 px tall — and no
        # real font agrees: DejaVu wants 46, Segoe UI 53.  A ``QLineEdit`` given
        # a box shorter than its font's line centres the text and clips both
        # ends, which is how the name arrived on screen with its ascenders and
        # descenders cut.  ``SET_ACCOUNT_NAME_H`` stays as the design's floor;
        # the widget is as tall as the font on this machine actually needs, the
        # same way ``TextAction`` measures its width.
        self._line_h = QFontMetricsF(self.edit.font()).height()
        self.setFixedHeight(max(theme.SET_ACCOUNT_NAME_H,
                                round(self._line_h + theme.SP_HAIR
                                      + theme.UNDERLINE_W)))
        self.edit.setMaxLength(ACCOUNT_NAME_MAX)
        self.edit.setTextMargins(0, 0, 0, 0)
        self.edit.setPlaceholderText(self.UNNAMED)
        self.edit.setStyleSheet(
            "QLineEdit { background: transparent; border: none; color: %s; }"
            "QLineEdit::placeholder { color: %s; }"
            % (theme.TEXT_PRIMARY, theme.TEXT_SECONDARY)
        )
        # Return commits, and so does clicking away — a half-typed name is
        # saved rather than dropped, because a name is not a form: there is
        # nothing to submit and no way to be wrong.  Both paths are wired
        # explicitly rather than through ``editingFinished``, which Qt does not
        # promise to emit on a focus-out that changed nothing.
        self.edit.returnPressed.connect(self._publish)
        self.edit.installEventFilter(self)

    # -------------------------------------------------------------- contents
    def name(self) -> str:
        return self.edit.text()

    def set_name(self, name: str, force: bool = False):
        """Set from the profile — unless the user is in the middle of typing.

        The focus guard is the load-bearing half.  Any profile write anywhere
        fires ``profile_changed``, and the settings window is deliberately
        non-modal, so the app is free to write while this field is being edited
        — a resume position on every pause, once the player lands.  Without the
        guard that write replaces the user's half-typed name mid-keystroke and
        resets ``_committed`` under it, so the Return they type next does
        nothing at all.  Their text wins until they commit it or press Escape.

        ``force`` is the one case that outranks them: their edit was **refused**
        by the profile.  Then the text under the cursor is a name no file
        holds, and leaving it there — even while they are still typing at it —
        is the divergence §2 forbids.  The only caller is
        ``SettingsWindow._on_rename``'s failure branch.
        """
        self._committed = name
        if self.edit.hasFocus() and not force:
            return
        if self.edit.text() != name:
            self.edit.setText(name)
        self._show_head()

    def _show_head(self):
        """At rest, a name longer than the field shows its START.

        ``setText`` and a commit both leave the cursor at the end, and a
        ``QLineEdit`` scrolls to keep its cursor visible even when it has no
        focus — so ``Ian Guthrie Longname`` rested as ``an Guthrie Longname``,
        with the one character a name is recognised by cut off.  Twenty-four
        characters of ``T_DISPLAY`` do not fit 468 px on any font, so the tail
        is what has to go, and it goes here rather than the window growing.
        """
        if not self.edit.hasFocus():
            self.edit.setCursorPosition(0)

    def _publish(self):
        """Hand the typed name out.  Not called ``_commit``: ``UserProfile``
        has one of those and it means "write to disk", and the two appear in
        the same call stack one line apart."""
        text = self.edit.text().strip()
        if text != self._committed:
            self._committed = text
            self.name_committed.emit(text)

    # ----------------------------------------------------------------- state
    @property
    def hot(self) -> bool:
        return self.underMouse() or self.edit.hasFocus()

    def eventFilter(self, obj, event):
        if obj is self.edit:
            if event.type() == event.Type.FocusOut:
                self._publish()
                self._show_head()
                self.update()
            elif event.type() == event.Type.FocusIn:
                self.update()
            elif (event.type() == event.Type.KeyPress
                    and event.key() == Qt.Key_Escape):
                # Revert, then hand focus back to the SCREEN rather than
                # dropping it: the second Escape then closes the screen, the
                # way Escape does on every other screen in this window.
                self.edit.setText(self._committed)
                parent = self.parentWidget()
                if parent is not None:
                    parent.setFocus()
                else:
                    self.edit.clearFocus()
                return True
        return super().eventFilter(obj, event)

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        # The underline and the clearance below it are part of the control, so
        # a press anywhere in the box lands in the field.
        self.edit.setFocus()
        event.accept()

    def line_height(self) -> float:
        """The font's own line box — what the edit is sized to."""
        return self._line_h

    def resizeEvent(self, event):
        self.edit.setGeometry(0, 0, self.width(), round(self._line_h))
        super().resizeEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        y = self.height() - theme.UNDERLINE_W
        p.fillRect(QRectF(0, y, self.width(), theme.UNDERLINE_W),
                   QColor(theme.ACCENT_BASE) if self.hot
                   else QColor(*theme.LINE_TRACK_RGBA))
        p.end()


# ======================================================= the Top 4 search field

class Top4SearchField(QWidget):
    """How a title gets into the Top 4 — §9.9, and the app's third text input.

    **It is not Explore's search hexagon, and it cannot be.**  The user asked for it
    beside the screen title, on the top line, and that line is ``SET_TITLE_H``
    18 px tall; ``SHAPE_NAV`` is 56.  So this is the ``AccountNameField``
    idiom — a bare ``QLineEdit`` and a glyph — rather than a control with a
    surface of its own.

    **And it draws no underline.**  ``AccountNameField`` needs one because
    nothing else says its text is editable; here the header rule already runs
    ``SP_SM`` below this line, and a second rule that close would read as a
    mistake.  The screen paints the accent *onto that rule*, under this field's
    own width, when it is hot — see ``Top4Screen.paint_extra``.  One line, two
    jobs, and no new mark invented for a screen that already has three.

    Like ``SearchBar`` it reports and does not decide: the panel is a child of
    the screen, and the screen owns the library.  The two fields are not one
    class because almost nothing survives the move — the hexagon, the placement
    and the underline rule all differ — and what they genuinely share is the
    panel and its key handling, which is where it lives.
    """

    query_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(theme.SET_TITLE_H)
        self._menu = None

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
        self.edit.textChanged.connect(
            lambda text: self.query_changed.emit(text))
        self.edit.installEventFilter(self)

    # ----------------------------------------------------------------- state
    def set_menu(self, menu):
        self._menu = menu

    def text(self) -> str:
        return self.edit.text()

    def field_left(self) -> float:
        """Where the text starts — the glyph's width and its clearance."""
        return theme.SET_SEARCH_GLYPH + theme.SP_SM

    @property
    def hot(self) -> bool:
        return self.underMouse() or self.edit.hasFocus()

    # ----------------------------------------------------------------- events
    def eventFilter(self, obj, event):
        if obj is not self.edit:
            return super().eventFilter(obj, event)
        if event.type() in (event.Type.FocusIn, event.Type.FocusOut):
            self.update()
            parent = self.parentWidget()
            if parent is not None:
                parent.update()          # the rule under it is the screen's
        elif event.type() == event.Type.KeyPress:
            if self._menu is not None and self._menu.handle_key(event):
                return True
            if event.key() == Qt.Key_Escape:
                parent = self.parentWidget()
                if parent is not None:
                    parent.setFocus()
                return True
        return super().eventFilter(obj, event)

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        self.edit.setFocus()
        event.accept()

    def resizeEvent(self, event):
        x = self.field_left()
        self.edit.setGeometry(round(x), 0,
                              max(0, round(self.width() - x)), self.height())
        super().resizeEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        draw_glyph(p, "search", theme.SET_SEARCH_GLYPH / 2.0,
                   self.height() / 2.0, theme.SET_SEARCH_GLYPH,
                   QColor(theme.ACCENT_BASE if self.hot
                          else theme.TEXT_TERTIARY))
        p.end()


# ============================================================ the slot button

class Top4SlotButton(FacetButton):
    """The small outline hexagon on a Top 4 line — opens that slot's menu.

    A hexagon and not a diamond, because the diamonds on this window all mean
    *a state* (the live account's mark, the flyouts' chosen option) and the
    hexagon is the family's shape for *an action* (§4).  It is an outline with
    nothing inside: the only glyph that would fit a 22 × 14 mark is three dots,
    and "more" is what an empty hexagon on a hovered line already says.

    A ``HIT_MIN`` widget that is only the ``TOP4_SLOT_HEX`` hexagon to the mouse.
    """

    def __init__(self, rank: int, parent=None):
        super().__init__(parent)
        self.rank = rank
        self.setFixedSize(theme.HIT_MIN, theme.HIT_MIN)
        self.setToolTip("Slot options")
        self.setAccessibleName("Slot %d options" % rank)

    def hex_rect(self) -> QRectF:
        w, h = theme.TOP4_SLOT_HEX
        return QRectF((self.width() - w) / 2.0, (self.height() - h) / 2.0, w, h)

    def click_shapes(self):
        return (hexagon(self.hex_rect(), theme.TOP4_SLOT_HEX_NOTCH),)

    def paint_body(self, p: QPainter):
        r = self.hex_rect()
        inset = self.body_inset()
        p.setPen(QPen(self.ink(), theme.BORDER_W))
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(hexagon(r, theme.TOP4_SLOT_HEX_NOTCH, inset))
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.drawPolygon(hexagon(r, theme.TOP4_SLOT_HEX_NOTCH - 1.5,
                                  inset + 3))


class Top4SlotMenu(FlyoutMenu):
    """What the slot button drops: the two moves, the two picture rows, remove.

    An ordinary ``FlyoutMenu`` at ``MENU_W_SUB``, rebuilt per open because
    **two things about a slot change what it can do**: the first and last ranks
    have one direction fewer to move in, and a slot with no still has nothing
    to reposition.  A row that can do nothing is left out rather than shown
    disabled, since the panel has no disabled look and inventing one for rows
    that appear on some slots and not others is not worth a fourth state.
    Three rows to five, and ``SETTINGS_H`` is set by the five (``theme`` §8.9).

    **The order changed on 2026-08-24, and destructive is now last.**  It used to be
    move · move · Remove · Add screenshot, which put the irreversible row in
    the middle and left the two picture rows separated by it.  Now the moves,
    then the picture rows, then Remove — the convention everywhere else, and it
    groups Reposition with what it belongs to.

    **Add becomes Replace when the slot already has a still.**  A slot being
    given a second picture is not being given its first one, and the row that
    opens Window 6 should not say it is.
    """

    MOVE_UP, MOVE_DOWN, REMOVE, ADD_SCREENSHOT, REPOSITION = (
        "move_up", "move_down", "remove", "add_screenshot", "reposition")

    def __init__(self, parent=None):
        # ``TOP4_SLOT_MENU_W`` and not ``MENU_W_SUB``: *Replace screenshot* is
        # 183 px at ``T_BUTTON`` and a 210 px panel leaves 166, so it shipped
        # elided as ``REPLACE SCREENS…`` with a quarter of the screen empty
        # beside it.  The Explore dropdowns keep their width; this menu holds
        # different words.
        super().__init__((), theme.TOP4_SLOT_MENU_W, parent)

    def rows_for(self, rank: int, has_still: bool = False) -> list:
        rows = []
        if rank > 1:
            rows.append((self.MOVE_UP, "Move up"))
        if rank < 4:
            rows.append((self.MOVE_DOWN, "Move down"))
        rows.append((self.ADD_SCREENSHOT,
                     "Replace screenshot" if has_still else "Add screenshot"))
        if has_still:
            rows.append((self.REPOSITION, "Reposition still"))
        rows.append((self.REMOVE, "Remove"))
        return rows


# ===================================================================== screens

class Screen(QWidget):
    """Base for the four screens: the header band, and nothing else.

    Subclasses add children and override ``layout_body`` to place them under
    ``body_top()``.  The header is painted rather than built out of widgets —
    it is a string and a rule.
    """

    back_requested = Signal()

    def __init__(self, title: str, parent=None, back: bool = True):
        super().__init__(parent)
        self._title = title
        self.setFocusPolicy(Qt.StrongFocus)
        self.back = BackButton(self) if back else None
        if self.back is not None:
            self.back.clicked.connect(self.back_requested)

    # -------------------------------------------------------------- geometry
    def content_rect(self) -> QRectF:
        pad = theme.SET_PAD
        return QRectF(pad, pad,
                      max(0.0, self.width() - 2 * pad),
                      max(0.0, self.height() - 2 * pad))

    def title_x(self) -> float:
        """Indented on a screen that has a back mark; flush on the root."""
        if self.back is None:
            return float(theme.SET_PAD)
        return theme.SET_PAD + theme.SET_INDICATOR[0] + theme.SP_SM

    def rule_y(self) -> float:
        """The header rule's own y.

        Lifted out of ``paintEvent`` when the Top 4 picker needed to hang a
        panel below it and to paint an accent segment on it (§11.2): three
        places doing this addition is three places it can be done differently.
        """
        return theme.SET_PAD + theme.SET_TITLE_H + theme.SP_SM

    def body_top(self) -> float:
        return theme.SET_PAD + theme.SET_HEADER_H

    def resizeEvent(self, event):
        if self.back is not None:
            cx = theme.SET_PAD + theme.SET_INDICATOR[0] / 2.0
            cy = theme.SET_PAD + theme.SET_TITLE_H / 2.0
            self.back.move(round(cx - theme.HIT_MIN / 2.0),
                           round(cy - theme.HIT_MIN / 2.0))
        self.layout_body()
        super().resizeEvent(event)

    def layout_body(self):
        """Place the screen's own children.  Subclasses override."""

    # ----------------------------------------------------------------- paint
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        c = self.content_rect()
        draw_text(p, QRectF(self.title_x(), theme.SET_PAD,
                            c.right() - self.title_x(), theme.SET_TITLE_H),
                  self._title, theme.T_SECTION, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter)
        p.fillRect(QRectF(c.left(), self.rule_y(), c.width(), theme.RULE_W),
                   QColor(*theme.LINE_CONTROL_RGBA))
        self.paint_extra(p, c)
        p.end()

    def paint_extra(self, p: QPainter, content: QRectF):
        """Anything the screen draws itself rather than delegating."""

    # --------------------------------------------------------------- helpers
    def stack_rows(self, rows, top: float) -> float:
        """Lay a run of rows down the content box; return the next free y."""
        c = self.content_rect()
        y = top
        for row in rows:
            row.setFixedWidth(round(c.width()))
            row.move(round(c.left()), round(y))
            y += theme.SET_ROW_H
        return y

    def paint_row_rules(self, p: QPainter, rows, top: float):
        """The hairline BETWEEN rows — never above the first or below the last."""
        c = self.content_rect()
        for i in range(1, len(rows)):
            p.fillRect(QRectF(c.left(), top + i * theme.SET_ROW_H,
                              c.width(), theme.RULE_W),
                       QColor(*theme.LINE_CONTROL_RGBA))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.back is not None:
            self.back_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


# ================================================================ 1. the root

class RootScreen(Screen):
    """Seven items: five screen swaps, one window, one terminal.

    Four until 2026-09-05, five until 2026-09-06, six until 2026-09-20.
    **Playback** (§11.9) is the
    second row and not the last of the swaps, because the rows read top to
    bottom as *you, this machine, the household, the data*: what plays is the
    machine's, and the machine is not the household.  **Remote** (§11.10)
    sits third for the same reading — it is this machine reaching the house,
    which is still this machine's business and not yet the household's.
    **Startup** (§11.11) sits fourth, after Remote and before Swap Acc, for
    the same reading again: whether Cinéma starts at sign-in is this
    machine's, and it comes after Remote because a sign-in start exists for
    the Remote's sake — a server that has to be started by hand is not there
    when the second screen asks.
    """

    account_requested = Signal()
    playback_requested = Signal()
    remote_requested = Signal()
    startup_requested = Signal()
    swap_requested = Signal()
    manage_data_requested = Signal()
    close_requested = Signal()

    def __init__(self, parent=None):
        super().__init__("Settings", parent, back=False)
        self.acc_row = SettingsRow("Acc Settings", SettingsRow.SCREEN, self)
        self.playback_row = SettingsRow("Playback", SettingsRow.SCREEN, self)
        self.remote_row = SettingsRow("Remote", SettingsRow.SCREEN, self)
        self.startup_row = SettingsRow("Startup", SettingsRow.SCREEN, self)
        self.swap_row = SettingsRow("Swap Acc", SettingsRow.SCREEN, self)
        self.manage_row = SettingsRow("Manage Data", SettingsRow.WINDOW, self)
        self.close_row = SettingsRow("Close App", SettingsRow.TERMINAL, self)

        self.acc_row.clicked.connect(self.account_requested)
        self.playback_row.clicked.connect(self.playback_requested)
        self.remote_row.clicked.connect(self.remote_requested)
        self.startup_row.clicked.connect(self.startup_requested)
        self.swap_row.clicked.connect(self.swap_requested)
        self.manage_row.clicked.connect(self.manage_data_requested)
        self.close_row.clicked.connect(self.close_requested)

    def nav_rows(self):
        return (self.acc_row, self.playback_row, self.remote_row,
                self.startup_row, self.swap_row, self.manage_row)

    def foot_rule_y(self) -> float:
        c = self.content_rect()
        return c.bottom() - theme.SET_ROW_H - theme.SP_M - theme.RULE_W

    def layout_body(self):
        self.stack_rows(self.nav_rows(), self.body_top())
        # The stretch above the foot is what pins Close App to the bottom.
        c = self.content_rect()
        self.close_row.setFixedWidth(round(c.width()))
        self.close_row.move(round(c.left()), round(c.bottom() - theme.SET_ROW_H))

    def paint_extra(self, p: QPainter, c: QRectF):
        self.paint_row_rules(p, self.nav_rows(), self.body_top())
        p.fillRect(QRectF(c.left(), self.foot_rule_y(), c.width(), theme.RULE_W),
                   QColor(*theme.LINE_CONTROL_RGBA))


# ========================================================= 2. account settings

class AccountScreen(Screen):
    """The account's name, its number, and the way to the Top 4 picker.

    **The number moved down and the name took its place.**  ``T_DISPLAY`` still
    has exactly two callers — the resume title and this — because the name
    *replaced* the number at that size rather than joining it.  The number went
    into the micro label above it, which used to read ``ACCOUNT`` and now reads
    ``ACCOUNT 001``: one line, no new role, and the id stays visible because it
    is what every collection in the profile actually points at.

    That ordering is the point of the split.  ``account_id`` is a sequential
    surrogate allocated the way ``root_id`` is and it never changes; the name is
    a label over the top of it.  So renaming can never orphan a watchlist, and
    the screen shows the mutable thing large and the permanent thing small,
    which is the way round a person cares about them.
    """

    top4_requested = Signal()
    totals_requested = Signal()
    tv_totals_requested = Signal()
    name_committed = Signal(str)

    def __init__(self, parent=None):
        super().__init__("Account Settings", parent)
        self.name_field = AccountNameField(self)
        self.name_field.name_committed.connect(self.name_committed)
        self.top4_row = SettingsRow("Top 4", SettingsRow.SCREEN, self)
        self.top4_row.clicked.connect(self.top4_requested)
        self.totals_row = SettingsRow("Film Totals", SettingsRow.SCREEN, self)
        self.totals_row.clicked.connect(self.totals_requested)
        self.tv_totals_row = SettingsRow("TV Totals", SettingsRow.SCREEN, self)
        self.tv_totals_row.clicked.connect(self.tv_totals_requested)
        self._account_id = ""

    def account_id(self) -> str:
        return self._account_id

    def set_account(self, account_id: str, account_name: str):
        """Both at once: they are one fact and always arrive together."""
        self._account_id = account_id
        self.name_field.set_name(account_name)
        self.update()

    def nav_rows(self):
        return (self.top4_row, self.totals_row, self.tv_totals_row)

    def name_top(self) -> float:
        return self.body_top() + theme.T_MICRO.px + theme.SP_S

    def row_top(self) -> float:
        # The field's REAL height, not SET_ACCOUNT_NAME_H: the field measures
        # its font and may be taller than the design's floor (see the class).
        return self.name_top() + self.name_field.height() + theme.SP_XL

    def layout_body(self):
        c = self.content_rect()
        self.name_field.setFixedWidth(round(c.width()))
        self.name_field.move(round(c.left()), round(self.name_top()))
        self.stack_rows(self.nav_rows(), self.row_top())

    def paint_extra(self, p: QPainter, c: QRectF):
        draw_text(p, QRectF(c.left(), self.body_top(), c.width(),
                            theme.T_MICRO.px),
                  "Account %s" % self._account_id, theme.T_MICRO,
                  theme.TEXT_SECONDARY)
        self.paint_row_rules(p, self.nav_rows(), self.row_top())
        # One hairline above the rows, separating them from the name block.
        p.fillRect(QRectF(c.left(), self.row_top() - theme.RULE_W,
                          c.width(), theme.RULE_W),
                   QColor(*theme.LINE_CONTROL_RGBA))


class WatchTotalsScreen(Screen):
    """Watches per year in one log, §17.13 — text on the page, newest year
    first.  Built twice, for films and for TV shows; the two are never added up.

    Two screens down on purpose: asked for as something kept "in the back",
    and taken off the Log page when it was tried there.  Nothing on it can be
    pressed or edited, so the rows are painted rather than built.

    A dash is a figure nobody recorded, which is not the same as nought.
    """

    def __init__(self, title: str, parent=None):
        super().__init__(title, parent)
        self._log = None
        self._account_id = ""

    def set_user_log(self, log, account_id: str = ""):
        if log is not self._log:
            if self._log is not None:
                self._log.log_changed.disconnect(self.update)
            if log is not None:
                log.log_changed.connect(self.update)
        self._log = log
        self._account_id = str(account_id)
        self.update()

    def lines(self) -> list:
        """``(year, watches, first-time)`` as they are printed."""
        if self._log is None or not self._account_id:
            return []

        def figure(n):
            return "—" if n is None else "{:,}".format(n)

        return [(str(t.year), figure(t.watches), figure(t.new_entries))
                for t in self._log.year_totals(self._account_id)]

    def paint_extra(self, p: QPainter, c: QRectF):
        col = c.width() / 3.0
        line_h = theme.T_BODY.px + theme.SP_M

        def row(y, cells, role, colours):
            for i, (text, colour) in enumerate(zip(cells, colours)):
                draw_text(p, QRectF(c.left() + i * col, y, col, line_h), text,
                          role, colour, Qt.AlignVCenter
                          | (Qt.AlignRight if i else Qt.AlignLeft))

        y = self.body_top()
        row(y, ("Year", "Watches", "First time"), theme.T_MICRO,
            (theme.TEXT_SECONDARY,) * 3)
        for cells in self.lines():
            y += line_h
            if y + line_h > c.bottom():
                break
            row(y, cells, theme.T_BODY,
                (theme.TEXT_PRIMARY, theme.TEXT_PRIMARY, theme.TEXT_SECONDARY))


# =========================================================== 3. swap account

class SwapScreen(Screen):
    """The accounts that exist, and a way to make one.

    Nothing is typed, so nothing can be mistyped into an account that does not
    exist.  Numbers are sequential surrogates allocated the way ``root_id`` is
    — never derived from anything about the account — so nothing breaks if an
    account later gains a display name.

    Deleting an account is deliberately absent: it would be the only
    destructive action in the program, against the one file nothing can
    rebuild (§11.3).
    """

    account_chosen = Signal(str)
    new_account_requested = Signal()

    def __init__(self, parent=None):
        super().__init__("Swap Account", parent)
        self.account_rows = []
        self.new_action = TextAction("New account +", self)
        self.new_action.clicked.connect(self.new_account_requested)

    def set_accounts(self, accounts, live_id: str):
        """``accounts`` are ``profile.Account`` objects, in creation order.

        A row is labelled with ``display_name()`` and not with the number,
        because an account that has never been renamed answers that with
        ``Account 001`` — the exact string this list showed before names
        existed.  Naming nothing therefore changes nothing here.
        """
        for row in self.account_rows:
            row.setParent(None)
            row.deleteLater()
        self.account_rows = []
        for acc in accounts:
            kind = (SettingsRow.MARKED if acc.account_id == live_id
                    else SettingsRow.TERMINAL)
            row = SettingsRow(acc.display_name(), kind, self)
            row.clicked.connect(
                lambda _=False, a=acc.account_id: self.account_chosen.emit(a))
            row.show()
            self.account_rows.append(row)
        self.layout_body()
        self.update()

    def layout_body(self):
        c = self.content_rect()
        y = self.stack_rows(self.account_rows, self.body_top())
        self.new_action.move(round(c.left()), round(y + theme.SP_L))

    def paint_extra(self, p: QPainter, c: QRectF):
        self.paint_row_rules(p, self.account_rows, self.body_top())


# ============================================================ 4. Top 4 picker

class Top4Screen(Screen):
    """Pick a slot, then search for a title.

    Build-order item 16, finished.  The slots are ``profile.top_4`` — four
    ``MediaRef`` or ``None`` — and the titles now come from ``Library``, which
    is what the placeholder table at the foot of this module was waiting for.
    **It was deleted rather than edited**, as §11 required.

    **A search field replaced a list, and it had to.**  The offered titles were
    three hard-coded rows; the real library is 4,243 and the screen is 520 px
    wide.  There is no list that shows 4,243 rows usefully in a settings
    window, so the way in is a query — which is the same answer Explore's bar
    gives, and the same panel.

    **What sits under the triangles is the Top 4 itself**, four painted lines
    of title and year.  Not rows: nothing there is clickable, so ``SET_ROW_H``'s
    hit-target floor does not apply and four lines fit the window's minimum
    where four rows would not.  An empty slot paints a blank line rather than
    being skipped, so line 3 is always rank 3 — which is what lets the block
    carry no numerals of its own while the triangles above it do.

    **Rank is read off the slots, never stored twice** — the same reason
    ``slot_polygon`` is the one source for both painting and hit-testing.

    The slots reuse ``Top4Display``'s geometry at a scale that fits a 520 px
    window: the step is half a base, and that IS the interlock; direction
    alternates; z descends with rank, so the group reads woven rather than
    merely adjacent.
    """

    TRI_BASE = 96
    TRI_H = 92
    TRI_STEP = TRI_BASE // 2          # half a base — the interlock

    slot_chosen = Signal(int)         # 1–4
    #: A title was chosen out of the panel.  Carries the ``RailItem``, because
    #: the window has to build a `MediaRef` from it and that wants the title and
    #: the wash index as well as the id.  **Not** the old ``title_chosen(int)``,
    #: which meant "index into the offered list" — a list that no longer exists,
    #: and a same-named signal with a new payload is the trap §16.3 records.
    suggestion_chosen = Signal(object)
    #: The slot menu's three writes and its one window, each carrying the RANK
    #: the menu was opened on.  The screen reports; the window writes (§11).
    slot_move_requested = Signal(int, int)      # rank, delta (-1 up, +1 down)
    slot_remove_requested = Signal(int)
    slot_screenshot_requested = Signal(int)
    #: Window 7 (§5).  The screen reports; the window opens and writes.
    slot_reposition_requested = Signal(int)

    def __init__(self, parent=None):
        super().__init__("Top 4", parent)
        self._slots = [None] * 4
        # The four slots described by the library — title and year for the block
        # under the triangles.  Rebuilt from ``_slots`` on every change, never
        # held independently: two lists of the same four titles is one list too
        # many, and the second one is always the stale one.
        self._slot_items = (None,) * 4
        self._library = None
        #: §17's log, for the mark on the suggestion rows only — this screen
        #: writes nothing to it and reads nothing else out of it (§19.6).
        self._log = None
        self._log_account = ""
        # The first empty slot, so the screen opens showing where a pick would
        # land.  Derived rather than hard-coded: a full Top 4 has no empty slot
        # and starts with none of them lit — the user picks the one to replace.
        self._active_slot = 1

        self.search = Top4SearchField(self)
        self.search.query_changed.connect(self._on_search_query)
        # Width is the field's own and the field's width is not known until the
        # screen is laid out, so it is set there, not here (§11.2).
        self.suggest_menu = TitleSuggestionMenu(theme.SETTINGS_MIN_W, self)
        self.suggest_menu.suggestion_chosen.connect(self._on_suggestion_chosen)
        self.search.set_menu(self.suggest_menu)

        # --- the four lines' slot buttons and their one menu -----------------
        # The lines stay painted (§11.2 — not rows); what changed is that each
        # now carries a control, shown only while its line is hovered.  So the
        # screen tracks the mouse itself, and the button is a child raised over
        # the line rather than the line becoming a widget.
        self.setMouseTracking(True)
        self._hover_line = 0                 # rank under the pointer, or 0
        self._menu_rank = 0                  # rank the open menu belongs to
        self.slot_buttons = []
        for rank in (1, 2, 3, 4):
            btn = Top4SlotButton(rank, self)
            btn.hide()
            btn.clicked.connect(lambda _=False, r=rank: self.open_slot_menu(r))
            self.slot_buttons.append(btn)
        self.slot_menu = Top4SlotMenu(self)
        self.slot_menu.row_clicked.connect(self._on_slot_action)
        # Leaving the screen by Back, or by typing into the search field, is
        # leaving the menu too.  Neither press reaches this screen's
        # mousePressEvent — the Back button and the field are children — so
        # click-away alone left the menu standing on a screen the user had
        # navigated off.
        self.back_requested.connect(self.close_slot_menu)

    # --------------------------------------------------------------- library
    def set_library(self, library):
        """Where the offered titles come from.  Called by ``SettingsWindow``.

        The old library is disconnected first, for the reason
        ``ExplorePage.set_library`` records: a second call that only added a
        connection would re-describe the slots twice per republish.
        """
        if self._library is not None:
            self._library.library_changed.disconnect(self._describe_slots)
        self._library = library
        if library is not None:
            library.library_changed.connect(self._describe_slots)
        self._describe_slots()

    def set_logs(self, log, account_id: str = ""):
        """§17's two logs, and whose they are — for the mark on the suggestion rows.

        **This screen wanted it most** (§19.6).  A Top 4 slot is a *ranking*,
        and whether you have already written about a title is the most relevant
        thing a picker for one could carry.  The Log page's own picker has said
        so since it was built; this one printed title and year and nothing
        else.

        The account id is passed rather than a profile, because that is the
        whole of what is needed and this screen already has a profile it does
        not read for anything else.  It is refreshed on every open, so a swap
        cannot leave the marks describing the previous account's log.
        """
        self._log = log
        self._log_account = str(account_id or "")

    def _describe_slots(self):
        """Ask the library for the four slots' titles and years, in one query.

        A rebuilt library can rename or drop a title, so this runs on
        ``library_changed`` as well as on every profile write.  A slot the
        library no longer knows keeps the profile's own title and loses its
        year — ``hydrate_all`` decides that, not this screen.
        """
        if self._library is None:
            # No library is an ordinary state (a fresh install), and a slot
            # still has to print SOMETHING: the profile's own title and wash,
            # which is exactly ``Library._hydrate_one``'s fallback for a title
            # the library does not know.  Without this the triangle painted
            # and the line under it was blank.
            self._slot_items = tuple(
                None if r is None else RailItem(
                    media_id=r.media_id, title_text=r.media_title,
                    wash_index=r.wash_index, owned=False)
                for r in self._slots)
        else:
            self._slot_items = self._library.hydrate_all(self._slots)
        # A menu open on a slot that just changed is a menu over stale facts.
        self.close_slot_menu()
        self._place_slot_buttons()
        self.update()

    # ----------------------------------------------------------------- slots
    def slots(self) -> tuple:
        return tuple(self._slots)

    def slot_items(self) -> tuple:
        """The four slots as ``RailItem`` or ``None`` — what the block prints."""
        return tuple(self._slot_items)

    def set_slots(self, refs):
        """The live ``profile.top_4``.  Four entries; ``None`` is empty.

        The lit slot **advances** when the one it was on becomes filled, so
        picking four titles in a row is four presses and no slot management.
        It is left alone otherwise, or clicking a filled slot to replace it
        would be undone by the very repaint that press caused.
        """
        self._slots = list(refs)[:4] + [None] * max(0, 4 - len(refs))
        if self._active_slot == 0 or self._slots[self._active_slot - 1] is not None:
            self._active_slot = next(
                (i + 1 for i, s in enumerate(self._slots) if s is None), 0)
        self._describe_slots()

    def active_slot(self) -> int:
        """The rank a title press would land in; 0 when none is lit."""
        return self._active_slot

    def slot_rank_of(self, media_id: str) -> int:
        """Which of THIS WIDGET's slots holds ``media_id``, or 0.

        ``UserProfile.top_4_rank`` answers the same question from the file.
        The two agree by construction — the slots come from the profile — and
        they are named apart so a caller has to say which it meant.
        """
        for i, held in enumerate(self._slots):
            if held is not None and held.media_id == media_id:
                return i + 1
        return 0

    # ---------------------------------------------------------------- search
    def _on_search_query(self, text: str):
        """A keystroke in the field.  Ask the library, show or hide the panel.

        **Unscoped, deliberately.**  Explore's bar passes its page state so the
        panel obeys the source toggle and the hide flags; there is no such state
        here, and a Top 4 is a favourite rather than a browse — offering only
        movies, or only 4K copies, would be answering a question the screen
        never asked.
        """
        self.close_slot_menu()
        items = ()
        if self._library is not None:
            items = self._library.suggest_titles(text)
        if not items:
            self.suggest_menu.hide()
            return
        # Below the header RULE, not below the field: the rule is this field's
        # underline (§11.2), and a panel hung ``SP_SM`` under the field would
        # cover the very accent that says the field is live.
        y = self.rule_y() + theme.RULE_W + theme.SP_SM
        self.suggest_menu.set_panel_width(self.search.width())
        self.suggest_menu.set_max_height(self._room_below(y))
        self.suggest_menu.set_items(items)
        # A title you have already written about carries the mark, so you learn
        # it before you pick rather than after — the Log page's own picker, in
        # the three places that were missing it (§19.6).  The marks are set
        # every time, including to the empty set, or a screen opened once with
        # a log and once without would keep the first answer.
        logged = (self._log.logged_library_ids(self._log_account)
                  if self._log is not None and self._log_account
                  else frozenset())
        self.suggest_menu.set_markable(True)
        self.suggest_menu.set_marks({i.media_id for i in items
                                     if i.media_id in logged})
        self.suggest_menu.move(round(self.search.x()), round(y))
        self.suggest_menu.show()
        self.suggest_menu.raise_()

    def _room_below(self, y: float) -> int:
        """How tall the panel may be here.  ``SET_PAD`` clear of the foot.

        The window is resizable and its minimum is 320 tall, so this is
        measured rather than fixed: at 520 × 400 six rows fit, at the minimum
        four, and past that the panel scrolls — which is ``FlyoutMenu``'s own
        answer and needs nothing new here.
        """
        return max(0, round(self.height() - y - theme.SET_PAD))

    def _on_suggestion_chosen(self, media_id: str):
        """Commit.  The panel closes; the window does the writing.

        The field keeps its text — a click is not an autocomplete (§9.9) — so
        picking a second title is one more keystroke and not a retype.
        """
        item = self.suggest_menu.item_for(media_id)
        self.suggest_menu.hide()
        if item is not None:
            self.suggestion_chosen.emit(item)

    def slot_polygon(self, i: int):
        """Slot ``i``'s triangle — the ONE source for painting and hit-testing.

        Two copies of this arithmetic is how a control ends up drawn in one
        place and clickable in another, which is the class of bug §4's
        ``hitButton`` overrides exist to prevent everywhere else in the app.
        """
        c = self.content_rect()
        y = self.body_top()
        left = c.left() + i * self.TRI_STEP
        return triangle(left + self.TRI_BASE / 2.0, y + self.TRI_H / 2.0,
                        self.TRI_BASE, self.TRI_H,
                        "down" if i % 2 == 0 else "up")

    def slot_at(self, pos) -> int:
        """The rank under ``pos``, or 0.

        Tested in rank order because z descends with rank: where two triangles
        interlock, the one painted last is the one the user can see, and that
        has to be the one they hit.
        """
        pt = QPointF(pos)
        for i in range(len(self._slots)):
            if self.slot_polygon(i).containsPoint(pt, Qt.OddEvenFill):
                return i + 1
        return 0

    def mousePressEvent(self, event):
        # Click-away dismissal, the way ExplorePage does it: the menu is a
        # child, nothing grabs the mouse, so a press outside it lands here.
        if self._menu_rank:
            self.close_slot_menu()
            event.accept()
            return
        rank = self.slot_at(event.position())
        if rank:
            self._active_slot = rank
            self.slot_chosen.emit(rank)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def list_top(self) -> float:
        """Where the four title lines start — clear of the triangles."""
        return self.body_top() + self.TRI_H + theme.SP_XL

    # ------------------------------------------------------------ the lines
    def line_rect(self, rank: int) -> QRectF:
        """Line ``rank`` (1–4) — the ONE source for painting and hit-testing,
        for the reason ``slot_polygon`` gives."""
        c = self.content_rect()
        return QRectF(c.left(), self.list_top() + (rank - 1) * theme.TOP4_LINE_H,
                      c.width(), theme.TOP4_LINE_H)

    def line_at(self, pos) -> int:
        pt = QPointF(pos)
        for rank in (1, 2, 3, 4):
            if self.line_rect(rank).contains(pt):
                return rank
        return 0

    def year_width(self, rank: int) -> float:
        item = self._slot_items[rank - 1]
        year = str(item.year) if item is not None and item.year else ""
        return text_width(year, theme.T_TILE_META) if year else 0.0

    def hex_right(self, rank: int) -> float:
        """The drawn hexagon's right edge: ``TOP4_SLOT_GAP`` left of the year,
        or on the content edge when the line has no year."""
        yw = self.year_width(rank)
        right = self.line_rect(rank).right()
        return right - yw - (theme.TOP4_SLOT_GAP if yw else 0.0)

    def _place_slot_buttons(self):
        w, _h = theme.TOP4_SLOT_HEX
        for btn in self.slot_buttons:
            r = self.line_rect(btn.rank)
            cx = self.hex_right(btn.rank) - w / 2.0
            btn.move(round(cx - theme.HIT_MIN / 2.0),
                     round(r.center().y() - theme.HIT_MIN / 2.0))
        self._show_hover_button()

    def hover_line(self) -> int:
        return self._hover_line

    def _set_hover_line(self, rank: int):
        if rank != self._hover_line:
            self._hover_line = rank
            self._show_hover_button()
            self.update()

    def _show_hover_button(self):
        """Exactly one button visible: the hovered line's, or the open menu's,
        and only where the slot holds a title — an empty line has nothing to
        move, remove or photograph."""
        lit = self._menu_rank or self._hover_line
        for btn in self.slot_buttons:
            on = (btn.rank == lit and self._slots[btn.rank - 1] is not None)
            btn.setVisible(on)
            if on:
                btn.raise_()
        # The lines run under the suggestion panel's left edge, so a raised
        # button would poke through an open panel.  Panels stay on top: the
        # suggestion panel over the button, the slot menu over everything.
        if self.suggest_menu.isVisible():
            self.suggest_menu.raise_()
        self.slot_menu.raise_()

    def hideEvent(self, event):
        # The screen swapped out from under an open menu — Back, or the window
        # closing.  A menu still "open" on a hidden screen would eat the next
        # Escape and dismiss nothing the user could see.
        self.close_slot_menu()
        super().hideEvent(event)

    def mouseMoveEvent(self, event):
        self._set_hover_line(self.line_at(event.position()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        # Leaving for the line's own button is not leaving the line.
        if not any(b.underMouse() for b in self.slot_buttons):
            self._set_hover_line(0)
        super().leaveEvent(event)

    # ------------------------------------------------------- the slot menu
    def open_slot_menu(self, rank: int):
        """Drop the menu under line ``rank`` — or above it, near the foot.

        Below if it fits ``SET_PAD`` clear of the bottom, else above the line.
        Either way it may cover the triangles or the lines, which §11.2 already
        accepted for the search panel.  Right-aligned to the content edge,
        where the button is.

        **And when neither side fits, it clamps and scrolls** rather than being
        pushed to y 0 and silently cut off at the bottom, which is what
        ``max(0.0, y)`` alone used to do.  That was never visible at the
        opening size, but the window's minimum is 320 tall and *nothing* fits
        there — a rank-2 menu lost two of its four rows with no cue at all.
        ``set_max_height`` is ``FlyoutMenu``'s own answer, already carrying the
        four Explore dropdowns and the suggestion panel, and clipped rows at a
        panel's bottom edge are the same scroll cue the eighth tile is to a
        rail (§9.7).  ``SETTINGS_H`` 540 is what keeps this the exception.
        """
        if not 1 <= rank <= 4 or self._slots[rank - 1] is None:
            return
        self._menu_rank = rank
        self.slot_menu.set_max_height(0)          # natural height, then measure
        self.slot_menu.set_rows(
            self.slot_menu.rows_for(rank, self.slot_has_still(rank)))
        line = self.line_rect(rank)
        h = self.slot_menu.natural_height()
        below = line.bottom() + theme.SP_SM
        above = line.top() - theme.SP_SM - h
        floor = self.height() - theme.SET_PAD
        if below + h <= floor:
            y = below
        elif above >= 0:
            y = above
        else:
            # Neither.  Take the side with more room, pin it there, and let the
            # panel clamp itself to what is left.
            room_below = floor - below
            room_above = line.top() - theme.SP_SM
            y = below if room_below >= room_above else 0.0
            self.slot_menu.set_max_height(round(max(room_below, room_above)))
        self.slot_menu.move(round(line.right() - self.slot_menu.width()),
                            round(max(0.0, y)))
        self.slot_menu.show()
        self._show_hover_button()

    def slot_still(self, rank: int):
        """Slot ``rank``'s picture as a ``stills.StillView``, or ``None``.

        Resolved on demand rather than cached beside ``_slot_items``: the
        library memoises the lookup that costs anything, and a second list of
        four things derived from the first is the list that goes stale — which
        ``_describe_slots`` already says in as many words.
        """
        if not 1 <= rank <= 4:
            return None
        return stills.view_for_ref(self._library, self._slots[rank - 1])

    def slot_has_still(self, rank: int) -> bool:
        """Does slot ``rank`` hold a picture?  Read off the ref, not off the
        disk: the menu is asking what the profile SAYS, and a cache folder
        deleted behind the app's back should still offer Reposition rather than
        quietly dropping a row."""
        if not 1 <= rank <= 4:
            return False
        held = self._slots[rank - 1]
        return held is not None and held.still_at_s is not None

    def close_slot_menu(self):
        if self._menu_rank:
            self._menu_rank = 0
            self.slot_menu.hide()
            self._show_hover_button()

    def menu_rank(self) -> int:
        """The rank the open menu belongs to; 0 when it is closed."""
        return self._menu_rank

    def _on_slot_action(self, key: str):
        rank = self._menu_rank
        self.close_slot_menu()
        if not rank:
            return
        if key == Top4SlotMenu.MOVE_UP:
            self.slot_move_requested.emit(rank, -1)
        elif key == Top4SlotMenu.MOVE_DOWN:
            self.slot_move_requested.emit(rank, 1)
        elif key == Top4SlotMenu.REMOVE:
            self.slot_remove_requested.emit(rank)
        elif key == Top4SlotMenu.ADD_SCREENSHOT:
            self.slot_screenshot_requested.emit(rank)
        elif key == Top4SlotMenu.REPOSITION:
            self.slot_reposition_requested.emit(rank)

    def keyPressEvent(self, event):
        # The first Escape closes the slot menu; the second leaves the screen,
        # the convention the suggestion panel already keeps.  While the menu is
        # open the arrows and Return drive it, as they do every other flyout —
        # the buttons themselves are hover-revealed and so unreachable by Tab,
        # which makes this the menu's only keyboard path once it is open.
        if self._menu_rank:
            k = event.key()
            if k == Qt.Key_Escape:
                self.close_slot_menu()
            elif k == Qt.Key_Down:
                self.slot_menu.move_active_row(1)
            elif k == Qt.Key_Up:
                self.slot_menu.move_active_row(-1)
            elif k in (Qt.Key_Return, Qt.Key_Enter):
                chosen = self.slot_menu.active_key()
                if chosen:
                    self._on_slot_action(chosen)
            else:
                super().keyPressEvent(event)
                return
            event.accept()
            return
        super().keyPressEvent(event)

    def search_x(self) -> float:
        """The field's left edge: just past the title, on the same line.

        Measured off the painted title rather than hard-coded, so a screen
        renamed in §16 cannot leave the field overlapping its own heading.
        """
        return (self.title_x() + text_width(self._title, theme.T_SECTION)
                + theme.SET_SEARCH_GAP)

    def layout_body(self):
        c = self.content_rect()
        x = self.search_x()
        self.search.move(round(x), round(theme.SET_PAD))
        self.search.setFixedWidth(max(0, round(c.right() - x)))
        self._place_slot_buttons()
        self.close_slot_menu()

    def paint_extra(self, p: QPainter, c: QRectF):
        # The header rule is the search field's underline (§11.2), so the
        # segment under it goes accent while the field is hot.  Painted over
        # the rule ``Screen`` has already drawn, in the same place and at the
        # same weight — one line, not two.
        if self.search.hot:
            p.fillRect(QRectF(self.search.x(), self.rule_y(),
                              self.search.width(), theme.RULE_W),
                       QColor(theme.ACCENT_BASE))

        y = self.body_top()

        # z descends with rank, so paint 4 → 1 and let rank 1 land on top.
        for rank in (4, 3, 2, 1):
            i = rank - 1
            left = c.left() + i * self.TRI_STEP
            down = (i % 2 == 0)
            tri = self.slot_polygon(i)
            held = self._slots[i]
            lit = (rank == self._active_slot)

            if held is not None:
                # The still if the slot has one, the wash if it does not — the
                # same call Home's triangles make, so one slot cannot look like
                # two different things on two screens.  The framing is in
                # source fractions, which is what lets 96 x 92 here and
                # 176 x 170 there draw the same picture (§3).
                box = QRectF(left, y, self.TRI_BASE, self.TRI_H)
                if not stills.paint_still(p, box, tri, self.slot_still(rank)):
                    path = QPainterPath()
                    path.addPolygon(tri)
                    path.closeSubpath()
                    p.save()
                    p.setClipPath(path)
                    wash.paint_wash(p, box, held.wash_index, vignette=False)
                    p.restore()
                # A FILLED slot can be lit too, which is how a full Top 4 stays
                # editable: press the one to replace, then press a title.  It
                # gets the accent as an edge rather than a fill, because the
                # wash under it is the picture and nothing may sit on top of it.
                if lit:
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.BORDER_W))
                    p.drawPolygon(tri)
                # The numeral sits in from the WIDE edge, which alternates with
                # the triangle's direction — TOP4_NUM_INSET's own rule.
                inset = theme.TOP4_NUM_INSET[0 if down else 1]
                ny = (y + inset) if down else (y + self.TRI_H - inset
                                               - theme.T_NUMERAL.px)
                draw_text(p, QRectF(left, ny, self.TRI_BASE, theme.T_NUMERAL.px),
                          str(rank), theme.T_NUMERAL, theme.TEXT_PRIMARY,
                          Qt.AlignHCenter | Qt.AlignVCenter)
            else:
                p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
                p.setPen(QPen(QColor(theme.ACCENT_BASE) if lit
                              else QColor(*theme.LINE_CONTROL_RGBA),
                              theme.BORDER_W))
                p.drawPolygon(tri)

        # The Top 4 itself, in words: four lines of title and year, in rank
        # order, empties left blank so line 3 is always rank 3.  The year sits
        # at the right in TEXT_SECONDARY — the suggestion panel's own idiom, so
        # what the user picked looks like what they picked it out of.
        #
        # The title always stops short of where the slot hexagon sits, whether
        # or not the button is showing — a title that elided further on hover
        # would jump under the pointer.
        hex_w = theme.TOP4_SLOT_HEX[0]
        for i, item in enumerate(self._slot_items):
            rank = i + 1
            box = self.line_rect(rank)
            if item is None:
                continue
            year = str(item.year) if item.year else ""
            if year:
                draw_text(p, box, year, theme.T_TILE_META, theme.TEXT_SECONDARY,
                          Qt.AlignRight | Qt.AlignVCenter)
            title_right = self.hex_right(rank) - hex_w - theme.TOP4_SLOT_GAP
            draw_text(p, QRectF(box.left(), box.top(),
                                max(0.0, title_right - box.left()), box.height()),
                      item.title_text or item.media_id, theme.T_TILE_TITLE,
                      theme.TEXT_PRIMARY, Qt.AlignLeft | Qt.AlignVCenter,
                      elide=True)


# ================================================================ the confirm

# ============================================================ 5. playback

class PlaybackScreen(Screen):
    """§11.9 — how libVLC is started.  Six rows, one flyout, one sentence.

    Each row is a ``SettingsRow.CHOICE`` carrying its current value as the
    trailing text; pressing it opens the screen's one ``FlyoutMenu`` under the
    row with the row's choices, the current one marked.  A pick writes
    ``Preferences.set_playback`` and emits ``changed`` — the window turns that
    into a new libVLC instance (``MainWindow.on_playback_changed``); this
    screen never touches the player.

    The rows come from ``preferences.PLAYBACK_SETTINGS`` and nothing here
    names a setting: adding one there is adding a row here.  The sentence
    under them is ``platform_note`` — three of the six rows are Windows
    modules, and on any other system the screen says so instead of offering
    choices that do nothing.
    """

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__("Playback", parent)
        self._prefs = None
        self._open_key = ""
        self.rows = []
        for key, label, _choices in PLAYBACK_SETTINGS:
            row = SettingsRow(label, SettingsRow.CHOICE, self)
            row.clicked.connect(lambda _=False, k=key: self._open_menu(k))
            self.rows.append((key, row))
        self.menu = FlyoutMenu([], theme.PLAYBACK_MENU_W, self)
        self.menu.set_markable(True)
        self.menu.row_clicked.connect(self._on_choice)
        self.menu.hide()

    def set_preferences(self, prefs):
        self._prefs = prefs
        self.refresh()

    def refresh(self):
        for key, row in self.rows:
            value = (self._prefs.playback_value(key)
                     if self._prefs is not None else "")
            row.set_trailing(playback_label(key, value))

    def current_value(self, key: str) -> str:
        return (self._prefs.playback_value(key)
                if self._prefs is not None else "")

    def layout_body(self):
        self.stack_rows([row for _k, row in self.rows], self.body_top())

    def note_top(self) -> float:
        return self.body_top() + len(self.rows) * theme.SET_ROW_H + theme.SP_XL

    def paint_extra(self, p: QPainter, c: QRectF):
        self.paint_row_rules(p, [row for _k, row in self.rows], self.body_top())
        y = self.note_top()
        line_h = theme.T_TILE_META.px * theme.T_TILE_META.leading * 1.5
        draw_text(p, QRectF(c.left(), y, c.width(), line_h * 2),
                  platform_note(), theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap)
        draw_text(p, QRectF(c.left(), y + line_h * 2 + theme.SP_S, c.width(),
                            line_h),
                  "A change takes effect on the next film you open.",
                  theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignTop)

    # ------------------------------------------------------------- flyout
    def _open_menu(self, key: str):
        if self.menu.isVisible() and self._open_key == key:
            self.close_menu()
            return
        row = dict(self.rows)[key]
        choices = next(c for k, _l, c in PLAYBACK_SETTINGS if k == key)
        self._open_key = key
        self.menu.set_rows([(value, label) for value, label, _a in choices])
        self.menu.set_marks({self.current_value(key)})
        # Under the row, ``SP_SM`` on, hung from its right edge like the Top 4
        # slot menu; above it when the screen has no room below.
        line = QRectF(row.geometry())
        below = line.bottom() + theme.SP_SM
        h = self.menu.height()
        floor = self.height() - theme.SET_PAD
        y = below if below + h <= floor else max(0.0, line.top() - theme.SP_SM - h)
        self.menu.move(round(line.right() - self.menu.width()), round(y))
        self.menu.show()
        self.menu.raise_()

    def close_menu(self):
        self.menu.hide()
        self._open_key = ""

    def _on_choice(self, value: str):
        key = self._open_key
        self.close_menu()
        if not key or self._prefs is None:
            return
        if self._prefs.set_playback(key, value):
            self.refresh()
            self.changed.emit()

    def mousePressEvent(self, event):
        if self.menu.isVisible():
            self.close_menu()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.menu.isVisible():
            self.close_menu()
            event.accept()
            return
        super().keyPressEvent(event)


# ============================================================== 6. remote

class RemoteScreen(Screen):
    """§11.10 — the Remote: whether this Cinéma listens for a second screen.

    One ``SettingsRow.CHOICE`` row carrying **On** / **Off** as its trailing
    text — Playback's idiom, so the reader already knows what a row with a
    value on its right does — and under it three painted blocks the row's
    state decides: the address a screen can type, the six-digit pairing code
    (set in ``T_DISPLAY``, because a code is read across a room), and the
    screens already paired, each with a *Revoke* action.

    **The screen reports; the window and the server write.**  A pick emits
    ``switched(bool)``; the window writes ``Preferences.set_remote_enabled``
    and raises or lowers the live ``RemoteServer``, and this screen repaints
    from ``state_changed`` — never from its own click, §10.4.  A port that
    will not bind therefore shows *On* with a sentence under it, rather than
    a switch that quietly flipped itself back.
    """

    switched = Signal(bool)
    revoke_requested = Signal(int)

    def __init__(self, parent=None):
        super().__init__("Remote", parent)
        self._server = None
        self._prefs = None
        self.row = SettingsRow("Listen for a remote", SettingsRow.CHOICE, self)
        self.row.clicked.connect(self._toggle_menu)
        self.menu = FlyoutMenu([("on", "On"), ("off", "Off")],
                               theme.REMOTE_MENU_W, self)
        self.menu.set_markable(True)
        self.menu.row_clicked.connect(self._on_choice)
        self.menu.hide()
        self.revokes = []
        for _ in range(theme.REMOTE_DEVICE_ROWS):
            action = TextAction("Revoke", self, theme.T_MICRO,
                                tone=theme.DESTRUCTIVE_BASE)
            action.hide()
            self.revokes.append(action)
            action.clicked.connect(
                lambda a=action: self.revoke_requested.emit(
                    self.revokes.index(a)))

    # ---------------------------------------------------------------- seams
    def set_remote(self, server, prefs):
        if self._server is not None:
            try:
                self._server.state_changed.disconnect(self.refresh)
            except (RuntimeError, TypeError):
                pass
        self._server = server
        self._prefs = prefs
        if server is not None:
            server.state_changed.connect(self.refresh)
        self.refresh()

    def is_on(self) -> bool:
        return bool(self._server is not None and self._server.is_raised())

    def wants_on(self) -> bool:
        return bool(getattr(self._prefs, "remote_enabled", False))

    def devices(self) -> list:
        return list(self._server.devices()) if self._server is not None else []

    def refresh(self):
        self.row.set_trailing("On" if self.wants_on() else "Off")
        devices = self.devices()
        for i, action in enumerate(self.revokes):
            action.setVisible(i < len(devices))
        self.layout_body()
        self.update()

    # ------------------------------------------------------------- geometry
    def address_top(self) -> float:
        return self.body_top() + theme.SET_ROW_H + theme.SP_XL

    def code_top(self) -> float:
        return self.address_top() + theme.T_MICRO.px + theme.SP_S \
            + theme.REMOTE_LINE_H + theme.SP_L

    def devices_top(self) -> float:
        return self.code_top() + theme.T_MICRO.px + theme.SP_S \
            + theme.REMOTE_CODE_H + theme.SP_L

    def device_line(self, i: int) -> QRectF:
        c = self.content_rect()
        y = self.devices_top() + theme.T_MICRO.px + theme.SP_S \
            + i * theme.REMOTE_LINE_H
        return QRectF(c.left(), y, c.width(), theme.REMOTE_LINE_H)

    def layout_body(self):
        self.stack_rows([self.row], self.body_top())
        c = self.content_rect()
        for i, action in enumerate(self.revokes):
            line = self.device_line(i)
            action.move(round(c.right() - action.width()),
                        round(line.center().y() - action.height() / 2.0))

    # ---------------------------------------------------------------- paint
    def paint_extra(self, p: QPainter, c: QRectF):
        micro = theme.T_MICRO
        ter = theme.TEXT_TERTIARY
        sec = theme.TEXT_SECONDARY
        server = self._server
        # Address.
        y = self.address_top()
        draw_text(p, QRectF(c.left(), y, c.width(), micro.px + 4), "Address",
                  micro, sec)
        y += micro.px + theme.SP_S
        if self.is_on():
            addresses = server.addresses() or ["this machine"]
            text = "  ·  ".join("%s:%d" % (a, server.port()) for a in addresses)
        elif self.wants_on() and server is not None and server.error():
            text = server.error()
        else:
            text = "Lowered — nothing is listening"
        draw_text(p, QRectF(c.left(), y, c.width(), theme.REMOTE_LINE_H), text,
                  theme.T_BODY, theme.TEXT_PRIMARY if self.is_on() else ter,
                  elide=True)
        # Pairing code.
        y = self.code_top()
        draw_text(p, QRectF(c.left(), y, c.width(), micro.px + 4),
                  "Pairing code", micro, sec)
        y += micro.px + theme.SP_S
        code = server.pairing_code() if server is not None else ""
        draw_text(p, QRectF(c.left(), y, c.width(), theme.REMOTE_CODE_H),
                  code if code else "— — — — — —", theme.T_DISPLAY,
                  theme.TEXT_PRIMARY if code else theme.LINE_TRACK)
        # Paired screens.
        y = self.devices_top()
        devices = self.devices()
        draw_text(p, QRectF(c.left(), y, c.width(), micro.px + 4),
                  "Paired screens" if devices else "No screen paired yet",
                  micro, sec)
        for i, dev in enumerate(devices[:theme.REMOTE_DEVICE_ROWS]):
            line = self.device_line(i)
            when = str(dev.get("paired_at") or "").replace("T", " ")
            draw_text(p, QRectF(line.left(), line.top(),
                                line.width() - theme.REMOTE_REVOKE_W - theme.SP_M,
                                line.height()),
                      "%s%s" % (dev.get("name") or "Remote",
                                (" · paired %s" % when) if when else ""),
                      theme.T_TILE_TITLE, theme.TEXT_PRIMARY, elide=True)
        more = len(devices) - theme.REMOTE_DEVICE_ROWS
        foot = self.device_line(theme.REMOTE_DEVICE_ROWS).top() + theme.SP_S
        line_h = theme.T_TILE_META.px * theme.T_TILE_META.leading * 1.5
        note = ("Remote Cinéma on Windward finds this Cinéma by itself on the "
                "house network; type an address only if it cannot.  Playback "
                "over the remote is 1080p at most.")
        if more > 0:
            note = ("%d more paired screen%s not shown.  " %
                    (more, "" if more == 1 else "s")) + note
        draw_text(p, QRectF(c.left(), foot, c.width(),
                            max(0.0, c.bottom() - foot)),
                  note, theme.T_TILE_META, ter,
                  Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap)
        if line_h <= 0:                              # pragma: no cover
            return

    # -------------------------------------------------------------- flyout
    def _toggle_menu(self):
        if self.menu.isVisible():
            self.close_menu()
            return
        self.menu.set_marks({"on" if self.wants_on() else "off"})
        line = QRectF(self.row.geometry())
        self.menu.move(round(line.right() - self.menu.width()),
                       round(line.bottom() + theme.SP_SM))
        self.menu.show()
        self.menu.raise_()

    def close_menu(self):
        self.menu.hide()

    def _on_choice(self, value: str):
        self.close_menu()
        self.switched.emit(value == "on")

    def mousePressEvent(self, event):
        if self.menu.isVisible():
            self.close_menu()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.menu.isVisible():
            self.close_menu()
            event.accept()
            return
        super().keyPressEvent(event)


# ============================================================== 7. startup

#: The sentence under the switch.  Fixed: it describes what the switch does,
#: not what the registry holds — that is the status line's job.
STARTUP_NOTE = ("At sign-in Cinéma starts hidden — the tray icon brings it "
                "up.  Closing the window keeps it in the tray; Quit is in the "
                "tray menu or Close App below.")


class StartupScreen(Screen):
    """§11.11 — whether Cinéma starts with Windows, and whether it sits on
    the desktop.

    Two ``SettingsRow.CHOICE`` rows carrying **On** / **Off** — the Remote
    screen's idiom, so the reader already knows it — *Start with Windows*
    and *Desktop shortcut*, one flyout between them (Playback's ``_open_key``
    arrangement), and under them three painted blocks in Playback's note
    idiom: a fixed sentence saying what a sign-in start is, the Run entry's
    status line, and the shortcuts' status line.

    **The screen reports; the window writes** (§10.4).  A pick emits
    ``switched(bool)`` or ``desktop_switched(bool)``; ``MainWindow`` writes
    the preference, then the registry or the shortcut, and hands this screen
    the report of what is actually held — ``set_report`` /
    ``set_shortcut_report`` — which is the only thing that repaints it.
    Never from its own click.  The Start Menu shortcut has no row: it is the
    app's identity to Windows (``app/shortcut.py`` says why) and is kept
    whatever the desktop row says.

    **The status line prints the command that is ACTUALLY registered**, read
    back from the registry, and not the preference.  A switch that says On
    over a Run entry that points at a folder that has since moved, or at a
    Python that was reinstalled, is a switch that lies: Windows will run the
    entry, find nothing, and say nothing.  ``StartupReport.describe`` names
    that state ("Registered, but pointing at …") and this line is where it is
    seen — the one place the lie can be caught.  A registry command is long,
    so the line word-wraps and is given the rest of the screen.
    """

    switched = Signal(bool)
    desktop_switched = Signal(bool)

    #: The two rows' keys — what ``_open_key`` holds while the flyout is up.
    STARTUP_KEY, SHORTCUT_KEY = "startup", "shortcut"

    def __init__(self, parent=None):
        super().__init__("Startup", parent)
        self._prefs = None
        self._report = None
        self._shortcut_report = None
        self._open_key = ""
        self.row = SettingsRow("Start with Windows", SettingsRow.CHOICE, self)
        self.row.clicked.connect(lambda: self._toggle_menu(self.STARTUP_KEY))
        self.shortcut_row = SettingsRow("Desktop shortcut", SettingsRow.CHOICE,
                                        self)
        self.shortcut_row.clicked.connect(
            lambda: self._toggle_menu(self.SHORTCUT_KEY))
        self.menu = FlyoutMenu([("on", "On"), ("off", "Off")],
                               theme.STARTUP_MENU_W, self)
        self.menu.set_markable(True)
        self.menu.row_clicked.connect(self._on_choice)
        self.menu.hide()

    # ---------------------------------------------------------------- seams
    def set_preferences(self, prefs):
        self._prefs = prefs
        self.refresh()

    def set_report(self, report):
        """What the registry holds — from ``MainWindow``, after every write
        and once when the window is built."""
        self._report = report
        self.refresh()

    def set_shortcut_report(self, report):
        """What the two shortcuts hold — the same arrangement, one row down."""
        self._shortcut_report = report
        self.refresh()

    def wants_on(self) -> bool:
        return bool(getattr(self._prefs, "startup_enabled", False))

    def wants_desktop(self) -> bool:
        return bool(getattr(self._prefs, "desktop_shortcut_enabled", False))

    def status_text(self) -> str:
        """The Run entry's status line as it will be painted — the report's
        sentence, or nothing until a report has arrived."""
        return self._report.describe() if self._report is not None else ""

    def shortcut_status_text(self) -> str:
        """The shortcuts' status line, on the same terms."""
        return (self._shortcut_report.describe()
                if self._shortcut_report is not None else "")

    def rows(self) -> tuple:
        return (self.row, self.shortcut_row)

    def refresh(self):
        self.row.set_trailing("On" if self.wants_on() else "Off")
        self.shortcut_row.set_trailing("On" if self.wants_desktop() else "Off")
        self.update()

    # ------------------------------------------------------------- geometry
    def note_line_h(self) -> float:
        return theme.T_TILE_META.px * theme.T_TILE_META.leading * 1.5

    def note_top(self) -> float:
        return (self.body_top() + theme.STARTUP_ROWS * theme.SET_ROW_H
                + theme.SP_XL)

    def status_top(self) -> float:
        return (self.note_top() + theme.STARTUP_NOTE_LINES * self.note_line_h()
                + theme.SP_S)

    def shortcut_status_top(self) -> float:
        """Under the Run entry's line, which is given ``STARTUP_STATUS_LINES``
        — a registry command is long — so the second line cannot ride up
        over the first however the first wraps."""
        return (self.status_top()
                + theme.STARTUP_STATUS_LINES * self.note_line_h() + theme.SP_S)

    def layout_body(self):
        self.stack_rows(list(self.rows()), self.body_top())

    # ---------------------------------------------------------------- paint
    def paint_extra(self, p: QPainter, c: QRectF):
        self.paint_row_rules(p, list(self.rows()), self.body_top())
        line_h = self.note_line_h()
        draw_text(p, QRectF(c.left(), self.note_top(), c.width(),
                            line_h * theme.STARTUP_NOTE_LINES),
                  STARTUP_NOTE, theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap)
        top = self.status_top()
        draw_text(p, QRectF(c.left(), top, c.width(),
                            line_h * theme.STARTUP_STATUS_LINES),
                  self.status_text(), theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap)
        top = self.shortcut_status_top()
        draw_text(p, QRectF(c.left(), top, c.width(),
                            max(0.0, c.bottom() - top)),
                  self.shortcut_status_text(), theme.T_TILE_META,
                  theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap)

    # -------------------------------------------------------------- flyout
    def _toggle_menu(self, key: str):
        if self.menu.isVisible() and self._open_key == key:
            self.close_menu()
            return
        row = self.row if key == self.STARTUP_KEY else self.shortcut_row
        wants = self.wants_on() if key == self.STARTUP_KEY else self.wants_desktop()
        self._open_key = key
        self.menu.set_marks({"on" if wants else "off"})
        line = QRectF(row.geometry())
        self.menu.move(round(line.right() - self.menu.width()),
                       round(line.bottom() + theme.SP_SM))
        self.menu.show()
        self.menu.raise_()

    def close_menu(self):
        self.menu.hide()
        self._open_key = ""

    def _on_choice(self, value: str):
        key = self._open_key
        self.close_menu()
        if key == self.SHORTCUT_KEY:
            self.desktop_switched.emit(value == "on")
        elif key == self.STARTUP_KEY:
            self.switched.emit(value == "on")

    def mousePressEvent(self, event):
        if self.menu.isVisible():
            self.close_menu()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.menu.isVisible():
            self.close_menu()
            event.accept()
            return
        super().keyPressEvent(event)


class ConfirmPanel(QWidget):
    """The app's only modal surface — and it is not a ``QMessageBox``.

    §6 records that no ``QMenu``, ``QAction``, toolbar, menu bar or status bar
    appears anywhere in the source, and that the four Explore dropdowns are
    custom widgets for exactly that reason.  A ``QMessageBox`` here would be
    the first OS-drawn surface in a program that paints every pixel it shows:
    system font, system button metrics, system corner radius, over Facet.

    **The asymmetry is deliberate.**  The destructive action takes the solid
    shape and the reversible one takes bare text — the reverse of the usual
    dialog convention, and right here: the accent hexagon is this app's
    primary-action shape on two other screens (Explore, Resume), so making
    Cancel the pill would teach the wrong thing about a shape used elsewhere.
    Escape cancels, the same key that closes a highlight band and a flyout.
    """

    confirmed = Signal()
    cancelled = Signal()

    def __init__(self, question: str, parent=None):
        super().__init__(parent)
        self._question = question
        self.setFocusPolicy(Qt.StrongFocus)
        self.close_button = HexButton("Close", None, theme.CONFIRM_BTN_W,
                                      theme.SHAPE_ACTION, self, accent=True)
        self.cancel_action = TextAction("Cancel", self)
        self.close_button.clicked.connect(self.confirmed)
        self.cancel_action.clicked.connect(self.cancelled)

    def panel_rect(self) -> QRectF:
        return QRectF((self.width() - theme.CONFIRM_W) / 2.0,
                      (self.height() - theme.CONFIRM_H) / 2.0,
                      theme.CONFIRM_W, theme.CONFIRM_H)

    def resizeEvent(self, event):
        r = self.panel_rect()
        by = r.bottom() - theme.SET_PAD - theme.SHAPE_ACTION
        self.close_button.move(round(r.left() + theme.SET_PAD), round(by))
        self.cancel_action.move(
            round(r.left() + theme.SET_PAD + theme.CONFIRM_BTN_W + theme.SP_XL),
            round(by + (theme.SHAPE_ACTION - self.cancel_action.height()) / 2.0))
        super().resizeEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(*theme.CONFIRM_SCRIM))
        r = self.panel_rect()
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.drawPolygon(panel(r))
        draw_text(p, QRectF(r.left() + theme.SET_PAD, r.top() + theme.SET_PAD,
                            r.width() - 2 * theme.SET_PAD,
                            theme.T_BODY.px * theme.T_BODY.leading),
                  self._question, theme.T_BODY, theme.TEXT_PRIMARY)
        p.end()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.cancelled.emit()
            event.accept()
            return
        super().keyPressEvent(event)


# ================================================================== the window

class SettingsWindow(QWidget):
    """Window 3 — the screen stack, the confirm panel, the two signals out.

    **This window is where the profile is edited.**  Three of its four screens
    read ``UserProfile`` and all three write to it — Account Settings renames,
    Swap Account swaps and creates, the Top 4 picker sets a slot — and every one
    of those writes comes back through ``profile_changed`` rather than being
    applied to the widget directly.  That round trip is deliberate: the file on disk is the
    only state, so a screen can never show something the file does not say —
    and Swap Acc, which changes every screen at once, needs no code of its own.
    """

    (ROOT, ACCOUNT, SWAP, TOP4, PLAYBACK, REMOTE, STARTUP,
     TOTALS, TV_TOTALS) = range(9)

    manage_data_requested = Signal()
    close_app_requested = Signal()
    #: §11.9 — a playback choice was written.  ``MainWindow`` rebuilds libVLC.
    playback_changed = Signal()
    #: §11.10 — the Remote row was switched.  ``MainWindow`` raises or
    #: lowers the server and writes the preference; the screen repaints
    #: from the server's ``state_changed``, never from the click.
    remote_switched = Signal(bool)
    remote_revoke_requested = Signal(int)
    #: §11.11 — the Startup row was switched.  ``MainWindow`` writes the
    #: preference and the Run entry, and hands the screen the report of what
    #: the registry then holds; the screen repaints from that, never from
    #: the click.
    startup_switched = Signal(bool)
    #: §11.11 — the Desktop shortcut row was switched.  The same split.
    desktop_shortcut_switched = Signal(bool)

    def __init__(self, parent=None, profile=None, library=None,
                 logs=None, preferences=None):
        # Qt.Window makes this a separate OS window with its own title bar and
        # taskbar entry, even though ``parent`` keeps it owned by the main
        # window (so it closes with the app and stays above it).
        super().__init__(parent, Qt.Window)

        self.setWindowTitle(f"{theme.APP_NAME} — Settings")
        self.resize(theme.SETTINGS_W, theme.SETTINGS_H)
        self.setMinimumSize(theme.SETTINGS_MIN_W, theme.SETTINGS_MIN_H)
        self.setStyleSheet(f"background: {theme.SURFACE_PAGE};")

        # A settings window with no profile has nothing to show on three of its
        # four screens, so it makes one rather than growing a null branch
        # through all of them.  The app always passes ``AppContext.profile``
        # and the smoke test always passes a sandboxed one; this fallback is
        # for a window built by hand, and it is loaded so that it behaves.
        if profile is None:
            profile = UserProfile()
            profile.load()
        self.profile = profile
        #: The live account this window last repainted for, so
        #: ``refresh_from_profile`` can tell a **swap** from the many other
        #: things that emit ``profile_changed``.  ``None`` until the first
        #: repaint, which is why that one never counts as a swap.
        self._account_id = None
        #: §17's two logs — assigned before anything can repaint, because
        #: ``refresh_from_profile`` runs during this constructor and pushes it
        #: to the picker.  The real value is set with the library below.
        self.logs = logs

        self.pages = QStackedWidget(self)
        self.root_screen = RootScreen(self)
        self.account_screen = AccountScreen(self)
        self.swap_screen = SwapScreen(self)
        self.top4_screen = Top4Screen(self)
        self.playback_screen = PlaybackScreen(self)
        self.remote_screen = RemoteScreen(self)
        self.startup_screen = StartupScreen(self)
        self.totals_screen = WatchTotalsScreen("Film Totals", self)
        self.tv_totals_screen = WatchTotalsScreen("TV Totals", self)
        for screen in (self.root_screen, self.account_screen,
                       self.swap_screen, self.top4_screen,
                       self.playback_screen, self.remote_screen,
                       self.startup_screen, self.totals_screen,
                       self.tv_totals_screen):
            self.pages.addWidget(screen)
        # §11.9.  A window built by hand gets an unloaded store, for the
        # profile's reason above: the screen behaves, and writes go nowhere
        # a person keeps.
        self.preferences = (preferences if preferences is not None
                            else Preferences())
        self.playback_screen.set_preferences(self.preferences)
        self.playback_screen.changed.connect(self.playback_changed)
        self.root_screen.playback_requested.connect(self.show_playback)
        self.playback_screen.back_requested.connect(self.show_root)
        # §11.10.  The screen is handed the live server by ``set_remote``,
        # which ``MainWindow`` calls once the server exists; built by hand
        # it shows the lowered state and its switch reaches nobody.
        self.root_screen.remote_requested.connect(self.show_remote)
        self.remote_screen.back_requested.connect(self.show_root)
        self.remote_screen.switched.connect(self.remote_switched)
        self.remote_screen.revoke_requested.connect(
            self.remote_revoke_requested)
        self.remote_screen.set_remote(None, self.preferences)
        # §11.11.  The screen reads the preference for its switch and is
        # handed its report by ``MainWindow`` (``set_report``); built by hand
        # it shows the switch and an empty status line, and its switch
        # reaches nobody.
        self.root_screen.startup_requested.connect(self.show_startup)
        self.startup_screen.back_requested.connect(self.show_root)
        self.startup_screen.switched.connect(self.startup_switched)
        self.startup_screen.desktop_switched.connect(
            self.desktop_shortcut_switched)
        self.startup_screen.set_preferences(self.preferences)

        self.root_screen.account_requested.connect(self.show_account)
        self.root_screen.swap_requested.connect(self.show_swap_account)
        self.root_screen.manage_data_requested.connect(self.manage_data_requested)
        self.root_screen.close_requested.connect(self.confirm_close)
        self.account_screen.top4_requested.connect(self.show_top4)
        self.account_screen.back_requested.connect(self.show_root)
        self.swap_screen.back_requested.connect(self.show_root)
        self.top4_screen.back_requested.connect(self.show_account)
        self.account_screen.totals_requested.connect(self.show_totals)
        self.totals_screen.back_requested.connect(self.show_account)
        self.account_screen.tv_totals_requested.connect(self.show_tv_totals)
        self.tv_totals_screen.back_requested.connect(self.show_account)

        # Built once and hidden rather than created per press: it is a reusable
        # control because account deletion (§11.3) will want it too.
        self.confirm = ConfirmPanel(f"Close {theme.APP_NAME}?", self)
        self.confirm.hide()
        self.confirm.confirmed.connect(self._on_confirmed)
        self.confirm.cancelled.connect(self.dismiss_confirm)

        # --- the profile ---------------------------------------------------
        self.account_screen.name_committed.connect(self._on_rename)
        self.swap_screen.account_chosen.connect(self.profile.swap_to)
        self.swap_screen.new_account_requested.connect(self.profile.new_account)
        self.top4_screen.suggestion_chosen.connect(self._on_suggested_title)
        self.top4_screen.slot_move_requested.connect(self._on_slot_move)
        self.top4_screen.slot_remove_requested.connect(self._on_slot_remove)
        self.top4_screen.slot_screenshot_requested.connect(
            self._on_slot_screenshot)
        self.top4_screen.slot_reposition_requested.connect(
            self._on_slot_reposition)
        self.profile.profile_changed.connect(self.refresh_from_profile)
        self.refresh_from_profile()

        # Window 6, built once and re-presented.  Parented here rather than to
        # the main window: it asks about a line of THIS window, and should go
        # with it.  (Manage Data is the other way round for the other reason —
        # a scan must outlive Settings; a question need not.)
        self.add_screenshot_window = AddScreenshotWindow(self)
        self.add_screenshot_window.still_chosen.connect(self._on_still_chosen)
        self.add_screenshot_window.still_cleared.connect(self._on_still_cleared)

        # Window 7, on the same terms and for the same reasons.
        self.reposition_window = RepositionStillWindow(self)
        self.reposition_window.framing_chosen.connect(self._on_framing_chosen)

        # --- the library ---------------------------------------------------
        # Only the Top 4 picker reads it, and only to offer titles and to put a
        # year beside the four it holds.  ``None`` is an ordinary state — a
        # fresh install with nothing matched — and the screen shows an empty
        # panel rather than refusing to open.
        self.library = library
        self.top4_screen.set_library(library)

        # --- the log -------------------------------------------------------
        # A fourth argument, and it keeps the shape the other three have: all
        # of them default, because a window built by hand in a test has to
        # work.  Only the Top 4 picker reads it, and only for the mark on its
        # suggestion rows (§19.6) — this window writes nothing to the log.
        # (Assigned at the top of this constructor as well, because
        # ``refresh_from_profile`` can run before this line.)
        self.logs = logs
        self._push_log_to_picker()

    def _push_log_to_picker(self):
        """Hand the picker both logs, each yearly total its own, and all of
        them the id of the account they belong to.

        Re-pushed on every ``profile_changed`` rather than passed once, because
        a swap changes whose log it is without the log itself changing — the
        same distinction §17.2 makes for the Log page, one window out.
        """
        account = (self.profile.live_account_id()
                   if self.profile is not None else "")
        logs = self.logs
        self.top4_screen.set_logs(logs, account)
        self.totals_screen.set_user_log(logs.films if logs else None, account)
        self.tv_totals_screen.set_user_log(logs.tv if logs else None, account)

    # ----------------------------------------------------------------- profile
    def refresh_from_profile(self):
        """Repaint every screen from the file.  The only path into the widgets.

        One method for all three screens rather than a handler per edit: a
        rename costs the swap list a rebuild it does not need, and in exchange
        there is no edit anywhere in the profile that can leave a screen behind.
        Swap Acc is what settles the trade — it changes all of them at once.
        """
        live = self.profile.live_account_id()
        if self._account_id is not None and live != self._account_id:
            # **§11.3's consequence, in the one place §11.3 does not list it.**
            # Windows 6 and 7 are OS windows of their own, opened ON a slot of
            # whichever account was live at the time — and they resolve that
            # slot at COMMIT time, through ``profile.top_4_rank(media_id)``.
            # Left standing across a swap they went on showing the old
            # account's title and then wrote the still into the new account's
            # ranking of it: one account asked for a screenshot and got
            # nothing, another never asked and silently got one.
            # ``closeEvent`` already closes them for the same reason a window
            # cannot outlive its subject; a swap changes the subject just as
            # completely.
            self.add_screenshot_window.close()
            self.reposition_window.close()
        self._account_id = live

        self.account_screen.set_account(live, self.profile.account_name())
        self.swap_screen.set_accounts(self.profile.accounts(), live)
        self.top4_screen.set_slots(self.profile.top_4())
        # A swap changes whose log the picker's marks describe without the log
        # changing at all, and this is the one signal that fires on a swap.
        self._push_log_to_picker()

    def _on_rename(self, account_name: str):
        # The id the SCREEN is showing, not the live one.  They agree whenever
        # a write succeeded; the point of asking the screen is the case where
        # one did not, and the account on screen is the one the user typed at.
        shown = self.account_screen.account_id()
        if self.profile.rename_account(shown, account_name):
            return
        # **A refused write must not leave the field ahead of the file.**
        # ``UserProfile._commit`` rolls the object back and deliberately does
        # NOT emit ``profile_changed`` — nothing happened, so nothing is
        # announced — which means the repaint that normally corrects this
        # screen never arrives.  The field has already moved ``_committed`` to
        # the typed text by then, so even Escape "reverts" to the phantom.
        # Forced past the focus guard: the guard exists to protect an edit in
        # progress from unrelated writes, and this is not an unrelated write —
        # it is this edit, refused.
        self.account_screen.name_field.set_name(self.profile.account_name(),
                                                force=True)

    def _on_suggested_title(self, item):
        """A chosen suggestion fills the lit slot — or clears it, chosen again.

        Choosing the title that already holds the lit slot **empties** it, which
        is the Filter dropdown's rule (§9.5: one option per dimension, cleared
        by clicking it again) rather than a new interaction.  With no slot lit
        the choice does nothing: a full Top 4 asks which one to replace first.

        **This is the one place a `MediaRef` is built out of a `RailItem`**, and
        it is here rather than on the screen because §11 keeps every write to
        the profile in this window.  ``media_path`` is left empty: a Top 4 entry
        names a title, and where its file is belongs to the library, which
        rebuilds — storing a path here would be storing a fact that goes stale.
        """
        rank = self.top4_screen.active_slot()
        if not rank or item is None:
            return
        held_rank = self.profile.top_4_rank(item.media_id)
        if held_rank == rank:
            self.profile.set_top_4_slot(rank, None)
            return
        if held_rank:
            # Already in the Top 4, somewhere else: move THAT ref rather than
            # minting a new one, or its ``still_at_s`` is lost on the way.
            self.profile.set_top_4_slot(rank, self.profile.top_4()[held_rank - 1])
            return
        self.profile.set_top_4_slot(rank, MediaRef(
            media_id=item.media_id,
            media_title=item.title_text,
            wash_index=item.wash_index,
        ))

    # --------------------------------------------------------- the slot menu
    def _on_slot_move(self, rank: int, delta: int):
        """Swap slot ``rank`` with its neighbour.  A swap, not a rotate: the
        neighbour may be empty, and an empty slot moving is still the ranking
        the user asked for — line 3 stays rank 3 either way (§11.2)."""
        other = rank + delta
        if not (1 <= rank <= 4 and 1 <= other <= 4):
            return
        slots = list(self.profile.top_4())
        slots[rank - 1], slots[other - 1] = slots[other - 1], slots[rank - 1]
        self.profile.set_top_4(slots)

    def _on_slot_remove(self, rank: int):
        # The hole stays (settled 2026-08-23): the picker already treats an
        # empty slot 2 as slot 2, and closing it up would renumber the rest
        # under the user.
        self.profile.set_top_4_slot(rank, None)

    def _slot_title(self, rank: int, held) -> str:
        """What to call slot ``rank`` in a window's title line.

        The library's description if it has one, the profile's own title if it
        does not — ``Library._hydrate_one``'s fallback, which is what keeps a
        slot the library no longer knows from opening a window with a blank
        heading.
        """
        item = self.top4_screen.slot_items()[rank - 1]
        return (item.title_text if item is not None else "") or held.media_title

    def _on_slot_screenshot(self, rank: int):
        held = self.profile.top_4()[rank - 1] if 1 <= rank <= 4 else None
        if held is None:
            return
        # ONE call for the length and the file.  ``probed_duration_s`` used to
        # answer the length alone, and the cutter then found its own file — so
        # a title with two copies validated against the longer and could open
        # the shorter.  ``still_source`` answers both from one row (§3).
        source = (self.library.still_source(held.media_id)
                  if self.library is not None else None)
        self.add_screenshot_window.set_data_dir(
            self.library.data_dir() if self.library is not None else None)
        self.add_screenshot_window.set_target(
            held.media_id, self._slot_title(rank, held), source,
            stills.view_for_ref(self.library, held),
            has_still=held.still_at_s is not None)
        self.add_screenshot_window.present()

    def _on_slot_reposition(self, rank: int):
        held = self.profile.top_4()[rank - 1] if 1 <= rank <= 4 else None
        if held is None:
            return
        view = stills.view_for_ref(self.library, held)
        if view is None:
            # The menu offers the row from the REF, so a cache folder deleted
            # behind the app's back reaches here with nothing to frame.  Send
            # the user to the window that can make one rather than doing
            # nothing, which is the failure a dead row would look like.
            self._on_slot_screenshot(rank)
            return
        self.reposition_window.set_target(
            held.media_id, self._slot_title(rank, held), view, rank)
        self.reposition_window.present()

    def _on_still_chosen(self, media_id: str, seconds: float):
        """Add screenshot committed a frame: record the moment it came from.

        By id, looked up at commit, because the slot may have moved while the
        window was open.  A title no longer in the Top 4 is simply not written.
        The picture is already on disk — the profile stores the one fact the
        cache cannot rediscover, which is the time the user meant.
        """
        rank = self.profile.top_4_rank(media_id)
        if rank:
            self.profile.set_top_4_still(rank, seconds)

    def _on_still_cleared(self, media_id: str):
        """Back to the wash.  The cached frame stays on disk — it is a cache
        with its own invalidation (§9.7), and re-choosing the same moment
        should be instant."""
        rank = self.profile.top_4_rank(media_id)
        if rank:
            self.profile.set_top_4_still(rank, None)

    def _on_framing_chosen(self, media_id: str, still_path: str,
                           focus_x: float, focus_y: float, zoom: float):
        """Window 7 finished — but only if it is still aiming at that frame.

        **Neither Window 6 nor Window 7 is modal**, and the picker behind them
        stays live, so a slot's still can be *replaced* while a framing is being
        made on the old one.  Committing on the id alone would then write an aim
        computed on one frame onto a different one — silently, and defeating the
        reset ``set_top_4_still`` had just performed for exactly that reason.
        Compared by the still's own file name, which **is** the timestamp in
        milliseconds, so the check cannot drift from the derivation.
        """
        rank = self.profile.top_4_rank(media_id)
        if not rank:
            return
        current = stills.view_for_ref(self.library,
                                      self.profile.top_4()[rank - 1])
        if current is None or str(current.path) != str(still_path):
            return
        self.profile.set_top_4_still_frame(rank, focus_x, focus_y, zoom)

    # ------------------------------------------------------------------ pages
    def show_root(self):
        self.pages.setCurrentIndex(self.ROOT)
        self.pages.currentWidget().setFocus()

    def show_account(self):
        self.pages.setCurrentIndex(self.ACCOUNT)
        self.pages.currentWidget().setFocus()

    def show_swap_account(self):
        self.pages.setCurrentIndex(self.SWAP)
        self.pages.currentWidget().setFocus()

    def show_top4(self):
        self.pages.setCurrentIndex(self.TOP4)
        self.pages.currentWidget().setFocus()

    def show_totals(self):
        self.pages.setCurrentIndex(self.TOTALS)
        self.pages.currentWidget().setFocus()

    def show_tv_totals(self):
        self.pages.setCurrentIndex(self.TV_TOTALS)
        self.pages.currentWidget().setFocus()

    def show_playback(self):
        self.playback_screen.refresh()
        self.pages.setCurrentIndex(self.PLAYBACK)
        self.pages.currentWidget().setFocus()

    def show_remote(self):
        self.remote_screen.refresh()
        self.pages.setCurrentIndex(self.REMOTE)
        self.pages.currentWidget().setFocus()

    def show_startup(self):
        self.startup_screen.refresh()
        self.pages.setCurrentIndex(self.STARTUP)
        self.pages.currentWidget().setFocus()

    def set_remote(self, server):
        """§11.10 — hand the screen the live server.  The window holds no
        reference of its own: the server is ``MainWindow``'s."""
        self.remote_screen.set_remote(server, self.preferences)

    # ---------------------------------------------------------------- confirm
    def confirm_close(self):
        self.confirm.setGeometry(self.rect())
        self.confirm.show()
        self.confirm.raise_()
        self.confirm.setFocus()

    def dismiss_confirm(self):
        self.confirm.hide()
        self.pages.currentWidget().setFocus()

    def _on_confirmed(self):
        self.confirm.hide()
        self.close_app_requested.emit()

    # ----------------------------------------------------------------- window
    def resizeEvent(self, event):
        self.pages.setGeometry(self.rect())
        if self.confirm.isVisible():
            self.confirm.setGeometry(self.rect())
        super().resizeEvent(event)

    def closeEvent(self, event):
        # A child that is its own OS window is not hidden with its parent, so
        # Windows 6 and 7 would otherwise stand alone, asking about a line of a
        # window that is no longer on screen.  Window 7's close COMMITS, which
        # is what it should do: the framing on screen is the one the user made,
        # and Settings closing is not a reason to throw it away.
        self.add_screenshot_window.close()
        self.reposition_window.close()
        super().closeEvent(event)

    def present(self):
        """Show, un-minimise and focus -- used for repeat button presses."""
        self.show()
        self.setWindowState(
            self.windowState() & ~Qt.WindowMinimized | Qt.WindowActive
        )
        self.raise_()
        self.activateWindow()
