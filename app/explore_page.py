"""The Explore page — ``LAYOUT.md`` §9.

The page is backed by ``app/library.py`` — what the user **owns**, never the
catalogue (§16.7).  Every control funnels into one ``apply_filters()``, which
is §9.5's rule and not a style preference: two controls each doing their own
narrowing is how selecting Anime silently drops the Non-4K flag.

Geometry is §9.11's table, applied literally at the 1440 × 900 reference.  The
window minimum was raised to match rather than the composition being made to
reflow, so nothing on this page recomputes a position from the widget's own
width except the two things that legitimately track an edge: the Home button's
corner and the results viewport's height.

**The page holds no data of its own and caches nothing.**  It holds four pieces
of *selection* state (§9.8) and asks the library again after every change.  The
library's own docstring says why a cache there would be wrong; a cache here
would be the same mistake one level further from the file.
"""

import math
from dataclasses import replace

from PySide6.QtCore import Qt, QPointF, QRectF, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QLineEdit, QWidget

from . import theme, user_tags
from .choose_popup import ChoosePopup
from .library import (RAIL_CAP, RAIL_FLOOR, RUNTIME_BANDS, LibraryQuery,
                      decade_label, decade_value)
from .rail_pool import RailPool
from .see_all_popup import SeeAllPopup
from .tiles import TileRow, TitleBand
from .user_tags import TagView
from .widgets import (FlyoutMenu, HexButton, HomeButton, TitleSuggestionMenu,
                      diamond, draw_glyph, draw_text, font_for, hexagon,
                      shape_region)

# ------------------------------------------------------------- the nine rails
# **``EXPLORE_RAIL_GENRES`` was deleted here on 2026-08-25, not edited** — §9.13
# and build item 30.  It held five genre headings per source and it was the
# thing the user was complaining about: *"arbitrary genres"*, and filtering
# *"just showing me a section of a genre of a filter"*.  Both complaints were
# true and the reasons were in the data rather than in the layout — 3,113 of
# 4,298 owned titles carry exactly three genres, so choosing five headings out
# of twenty-four is arbitrary by construction, and narrowing to Drama handed
# 1,683 titles to a sampler that drew twenty.
#
# What replaces it is ``app/rail_pool.py``: nine rails that are **jobs rather
# than subjects**, five of which rotate weekly from ranked, shuffled decks.
# Nothing is hard-coded here because nothing can be — the rows are whatever the
# library justifies this week.

# ============================================================= source toggle

class SourceToggle(QWidget):
    """Movies / TV — two interlocked diamonds, one widget.

    One widget and not two buttons, for two reasons that compound.  §9.1 needs
    a single state machine, because a click means "switch source" or "open
    subcategories" depending on which one is already selected.  And the
    diamonds overlap by 16 px: two ``QAbstractButton`` children would each own
    a rectangle whose transparent corners swallow clicks meant for the other,
    so they would need ``setMask()`` plus ``raise()`` juggling on every change.
    Hit-testing two polygons in one ``mousePressEvent`` has neither problem.

    Z-order follows **selection**, not index — the chosen diamond fills accent
    *and* comes to the front.  This is deliberately the opposite of the Top 4
    block, whose z descends with rank and never moves: there the layering is a
    picture of fixed data, here it is state.

    The consequence to remember: whichever diamond is in front owns the 16 px
    overlap, so selecting flips the hit areas.  The one behind is left about
    ``SRC_STEP`` px wide at its widest — exactly ``HIT_MIN``, with nothing
    spare.  Changing ``SRC_STEP`` eats a hit target, not just the look.

    **The widget is wider than the diamonds it holds, and starts left of the
    page margin.**  A label is centred under its own diamond, and "MOVIES" at
    ``T_MICRO`` measures about as wide as the 60 px diamond it sits under — so
    sizing this widget to ``SRC_W`` sheared the M's stem off against its own
    left edge.  The label's *box* overran the bottom by two as well — 60 + 8 +
    12 against a widget 78 tall — though nothing was visibly cut there, because
    ``T_MICRO`` is uppercased and neither label has a descender; that half is
    fixed against the next font, not against a screenshot.  Both are one
    mistake: the *labels*, not the diamonds, are the widest and lowest thing in
    here.  The widget is therefore ``SRC_BLOCK_W`` ×
    ``EXPLORE_BAND_H`` and the page shifts it left by ``SRC_OVERHANG``, which
    leaves both diamonds exactly where they were.  One other thing on the page
    moved with it — the TV panel, four px down onto the rule; ``theme`` §8.6
    says why that is kept and pinned.  Read ``SRC_OVERHANG`` before assuming a
    local x in here is a page x.
    """

    source_changed = Signal(str)            # P6 — a different source was chosen
    subcategory_requested = Signal()        # P7 — TV was clicked while selected
    # There is no matching signal for Movies.  §9.1 leaves Movies-while-selected
    # doing nothing, and the asymmetry belongs inside this state machine rather
    # than in a page-side `if which == "tv"` — the toggle is the one object that
    # knows TV has subcategories and Movies has none.

    def __init__(self, parent=None):
        super().__init__(parent)
        self._source = "movies"
        self._hover = ""
        self.setMouseTracking(True)
        # No cursor set here — the one control that sets it from its own hit
        # test.  ``FacetButton`` masks every other control to its outline, and
        # a mask here would cut away the labels painted under the diamonds.
        # The hand must not cover the whole rectangle either: 40 of this
        # widget's 144 px are room for the labels to overhang into, and it now
        # starts inside the page margin, so a blanket cursor would promise a
        # click over two strips of empty page either side of the diamonds.
        # Height is ``EXPLORE_BAND_H`` OR what the font's own line box needs,
        # whichever is larger — the ``AccountNameField`` rule (``theme`` §8.8).
        # T_MICRO's line box is 11.6 under this container's DejaVu fallback,
        # so the floor wins and the widget is 82.  The max is not decoration:
        # Carlito already measures 12.2, and the 40 px Segoe UI line box
        # theme.py §8.8 records works out near 13 here — a family a little
        # deeper again would clip against a fixed 82 exactly as the old fixed
        # 78 could have.  ``ceil``, not ``round``: half a pixel short is short.
        self.setFixedSize(theme.SRC_BLOCK_W,
                          math.ceil(max(theme.EXPLORE_BAND_H,
                                        theme.SHAPE_ENTRY + theme.SRC_LABEL_GAP
                                        + QFontMetricsF(
                                            font_for(theme.T_MICRO)).height())))
        # Tab only.  Click focus belongs to the rectangle, so a press on empty
        # ground beside a diamond used to light the selected one without
        # pressing it; ``mousePressEvent`` takes the focus itself, on a hit.
        self.setFocusPolicy(Qt.TabFocus)

    def source(self) -> str:
        return self._source

    def set_source(self, source: str):
        if source not in ("movies", "tv") or source == self._source:
            return
        self._source = source
        self.update()
        self.source_changed.emit(source)

    # ------------------------------------------------------------- geometry
    def _rect(self, which: str) -> QRectF:
        """One diamond, in LOCAL coordinates — offset by the label overhang."""
        x = theme.SRC_OVERHANG + (0 if which == "movies" else theme.SRC_STEP)
        return QRectF(x, 0, theme.SHAPE_ENTRY, theme.SHAPE_ENTRY)

    def _order(self):
        """Back to front — the unselected one is painted and hit-tested first."""
        other = "tv" if self._source == "movies" else "movies"
        return other, self._source

    def _at(self, pos) -> str:
        back, front = self._order()
        pt = QPointF(pos)
        for which in (front, back):        # front owns the overlap
            if diamond(self._rect(which)).containsPoint(pt, Qt.OddEvenFill):
                return which
        return ""

    # ---------------------------------------------------------------- mouse
    def mouseMoveEvent(self, event):
        which = self._at(event.position())
        self.setCursor(Qt.PointingHandCursor if which else Qt.ArrowCursor)
        if which != self._hover:
            self._hover = which
            self.update()

    def leaveEvent(self, event):
        self._hover = ""
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        which = self._at(event.position())
        if not which:
            # Not on a diamond is on the page: let it have the click.
            event.ignore()
            return
        event.accept()
        self.setFocus(Qt.MouseFocusReason)
        if which == self._source:
            # TV opens its subcategories.  Movies has no equivalent and
            # deliberately does nothing — the press inset is the only response.
            if which == "tv":
                self.subcategory_requested.emit()
        else:
            self.set_source(which)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Left, Qt.Key_Right):
            self.set_source("movies" if event.key() == Qt.Key_Left else "tv")
            event.accept()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            if self._source == "tv":
                self.subcategory_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    # -------------------------------------------------------------- drawing
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        for which in self._order():
            self._paint_one(p, which, selected=(which == self._source))
        p.end()

    def _paint_one(self, p: QPainter, which: str, selected: bool):
        box = self._rect(which)
        hot = (self._hover == which) or (self.hasFocus() and selected)

        if selected:
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.BORDER_W))
            p.setBrush(QColor(theme.ACCENT_BASE))
        else:
            p.setPen(QPen(QColor(theme.ACCENT_BASE) if hot
                          else QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
            p.setBrush(QColor(theme.SURFACE_CONTROL_HOVER if hot
                              else theme.SURFACE_CONTROL))
        p.drawPolygon(diamond(box, theme.BORDER_W / 2))

        # The label goes underneath because a diamond's usable interior cannot
        # hold a tracked 10 px word — the same constraint that forced every
        # glyph in the rejected Compass layout to label itself from below.
        label = "Movies" if which == "movies" else "TV"
        colour = (theme.TEXT_PRIMARY if selected
                  else (theme.ACCENT_BASE if hot else theme.TEXT_SECONDARY))
        # SRC_LABEL_W wide and centred on the DIAMOND, not on the widget: the
        # label names one source, and centring the pair's two labels on the
        # block would leave neither pointing at anything.
        ly = theme.SHAPE_ENTRY + theme.SRC_LABEL_GAP
        draw_text(p, QRectF(box.center().x() - theme.SRC_LABEL_W / 2.0, ly,
                            theme.SRC_LABEL_W, self.height() - ly),
                  label, theme.T_MICRO, colour, Qt.AlignHCenter | Qt.AlignTop)


# ================================================================ search field

class SearchBar(QWidget):
    """A ``QLineEdit`` living inside a Facet hexagon.

    Search is the only control on this page that **commits** instead of
    applying in place (§9.9): nothing on the page moves while you type, and
    when you commit, you leave.  It must not be turned into a live filter that
    narrows the rails as you type — that would make it a fifth filter on this
    page rather than a way to reach a different one, and the two behaviours
    cannot share a widget.

    That ban is on the *rails*, not on ``textChanged``.  The bar is wired to
    ``textChanged`` and asks the library for a suggestion list on every
    keystroke; what it narrows is a panel of its own, which is a way *out* of
    the page and not a sixth view of it.

    **The bar reports, the page decides.**  It emits the typed text and owns
    neither the library nor the panel: the panel has to be a child of the page
    or a 56 px hexagon would clip it, and the page is already the thing that
    knows how much room is below the header band.  What the bar does own is the
    keyboard, which it hands straight to the panel — see
    ``TitleSuggestionMenu.handle_key``.
    """

    #: Every keystroke, already stripped.  The page answers with ``set_menu``'s
    #: panel filled or hidden.  **Not** ``submitted``: nothing is submitted here
    #: any more, and a same-named signal meaning something new is the
    #: ``returnPressed`` trap §16.3 records.
    query_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(theme.SEARCH_W, theme.SHAPE_NAV)
        self._menu = None

        self.edit = QLineEdit(self)
        self.edit.setFrame(False)
        self.edit.setFont(font_for(theme.T_BUTTON))
        self.edit.setPlaceholderText("SEARCH")
        self.edit.setStyleSheet(
            "QLineEdit { background: transparent; border: none; color: %s; }"
            "QLineEdit::placeholder { color: %s; }"
            % (theme.TEXT_PRIMARY, theme.TEXT_SECONDARY)
        )
        x = theme.HEX_PAD_H + theme.HEX_GLYPH + theme.SP_SM
        self.edit.setGeometry(round(x), round((theme.SHAPE_NAV - 24) / 2),
                              round(theme.SEARCH_W - x - theme.HEX_PAD_H), 24)
        self.edit.textChanged.connect(
            lambda text: self.query_changed.emit(text))
        # The hexagon's border tracks the field's focus, so the drawn control
        # and the real one cannot disagree about which is active.
        self.edit.installEventFilter(self)

    def set_menu(self, menu):
        """The panel this bar drives.  Built and placed by the page."""
        self._menu = menu

    def text(self) -> str:
        return self.edit.text()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setMask(shape_region(self.rect(),
                                  (hexagon(QRectF(self.rect())),)))

    def eventFilter(self, obj, event):
        if obj is not self.edit:
            return super().eventFilter(obj, event)
        if event.type() in (event.Type.FocusIn, event.Type.FocusOut):
            self.update()
        elif event.type() == event.Type.KeyPress:
            # Arrows, Return and Escape belong to the panel while it is open.
            # Everything else — including Return with nothing to choose — falls
            # through to the field, where Return does nothing at all.
            if self._menu is not None and self._menu.handle_key(event):
                return True
            if event.key() == Qt.Key_Escape:
                # Hand focus to the PAGE rather than dropping it, so the second
                # Escape reaches the page's own handler.  ``AccountNameField``
                # settled this convention (§11.2).
                page = self.parentWidget()
                if page is not None:
                    page.setFocus()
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

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        lit = self.underMouse() or self.edit.hasFocus()
        box = QRectF(self.rect())
        p.setPen(QPen(QColor(theme.ACCENT_BASE) if lit
                      else QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(QColor(theme.SURFACE_CONTROL_HOVER if lit
                          else theme.SURFACE_CONTROL))
        p.drawPolygon(hexagon(box, theme.HEX_NOTCH, theme.BORDER_W / 2))

        draw_glyph(p, "search", theme.HEX_PAD_H + theme.HEX_GLYPH / 2.0,
                   box.center().y(), theme.HEX_GLYPH,
                   QColor(theme.ACCENT_BASE if lit else theme.TEXT_SECONDARY))
        p.end()


# ------------------------------------------------- the three named dropdowns
# §16.4 names one class per menu.  They are subclasses rather than three
# `FlyoutMenu(...)` calls with different arguments because the name is the
# thing worth having: a traceback that says `HideDropdown` locates the bug, and
# each subclass is the one place its rows and its width are written down.
# Behaviour stays in the base — Hide toggles on click, Filter opens on hover,
# and that difference is expressed by the page's connections, not by these.

class TVSubcategoryDropdown(FlyoutMenu):
    """`Live Action` · `Animated` · `Anime`.

    The labels are not the values: `media.category` stores `live_action`,
    `animated`, `anime`, so the keys here are the stored form and the label is
    mapped at display time.  There is no fourth "All" row — clicking the
    selected subcategory again clears it, which is the same gesture that clears
    a Filter dimension.
    """

    ROWS = [("live_action", "Live Action"), ("animated", "Animated"),
            ("anime", "Anime")]

    def __init__(self, parent=None):
        super().__init__(self.ROWS, theme.MENU_W_SUB, parent)
        self.set_markable(True)


class FilterDropdown(FlyoutMenu):
    """`Year` · `Genre` · `Country` · `Language` · `Length`, each opening a
    submenu on hover.

    Not markable: a dimension row shows it is active by taking
    ``TEXT_PRIMARY``, because the mark column would push the five labels away
    from the submenu arrows that are the row's actual affordance.

    **`Length` is the fifth, and it is a filter rather than a rail on purpose**
    — §9.13, and the distinction is the one that section says was got wrong
    once and is easy to get wrong again:

        Filter = what you arrive already knowing.
        Rail   = what you would never think to ask.

    "Something under ninety minutes, it's late" is arrived-already-knowing.  As
    rails the runtime cuts would have had to be ranked and capped at an
    arbitrary forty; as a filter they are exact, and they **compose** — *Horror,
    under 90 minutes* is a question this page could not ask before.

    The same rule is why `Hide`'s three flags are untouched: 4K is arrived-
    already-knowing ("I'm on the big television") and "SD copies worth
    replacing" is a rail nobody browses.  Same column, opposite verdicts.
    """

    ROWS = [("year", "Year"), ("genre", "Genre"),
            ("country", "Country"), ("language", "Language"),
            ("length", "Length")]

    def __init__(self, parent=None):
        super().__init__(self.ROWS, theme.MENU_W_FILTER, parent,
                         has_submenu=[k for k, _ in self.ROWS])


class FilterOptionDropdown(FlyoutMenu):
    """One dimension's options, opened beside `FilterDropdown`.

    Its rows are rebuilt every time the source toggle switches, because the
    other view's values match nothing here.
    """

    def __init__(self, parent=None):
        super().__init__([], theme.MENU_W_SUB, parent)
        self.set_markable(True)


class HideDropdown(FlyoutMenu):
    """`Adult` *(checked)* · `Logged` · `Non-4K`.  Checked means hidden.

    `Logged` is the odd one out: it answers from the profile's watch history,
    not from the library, which makes this page a consumer of profile data as
    well as media data.
    """

    ROWS = [("adult", "Adult"), ("logged", "Logged"), ("non4k", "Non-4K")]
    DEFAULTS = {"adult": True, "logged": False, "non4k": False}

    def __init__(self, parent=None):
        super().__init__(self.ROWS, theme.MENU_W_HIDE, parent)
        self.set_markable(True)


# =============================================================== results area

class ResultsView(QWidget):
    """The scrolling viewport the rails live in.

    Deliberately not a ``QScrollArea``: the scrollbar is the point of
    contention.  §9.11 makes the fifth rail's clip at the window's bottom edge
    the scroll cue, exactly as the eighth tile is the rail's, and a platform
    scrollbar down the right edge both duplicates that cue and puts a piece of
    unstyled chrome on the one page the design fills to the frame.  So the
    viewport clips its own content widget and the wheel moves it.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scroll = 0
        self.content = QWidget(self)
        self.content.move(0, 0)

    def max_scroll(self) -> int:
        return max(0, self.content.height() - self.height())

    def scroll_value(self) -> int:
        return self._scroll

    def set_scroll(self, value: int):
        value = max(0, min(int(value), self.max_scroll()))
        if value != self._scroll:
            self._scroll = value
            self.content.move(0, -value)

    def clamp(self):
        self.set_scroll(self._scroll)
        self.content.move(0, -self._scroll)

    def wheelEvent(self, event):
        self.set_scroll(self._scroll - event.angleDelta().y())
        event.accept()

    def resizeEvent(self, event):
        """Widen the content box **and everything stacked in it** — §8.5.

        ``content`` alone was not enough and the gap was silent: a ``QWidget``
        resizing does not resize its children, so the rails inside kept the
        width they were built at while the box around them grew.
        """
        super().resizeEvent(event)
        self.content.setFixedWidth(self.width())
        for child in self.content.children():
            setter = getattr(child, "set_row_width", None)
            if setter is not None:
                setter(self.width())
        self.clamp()


# ================================================================ the page

class ExplorePage(QWidget):
    """Everything §9 lists, laid out at §9.11's coordinates."""

    home_requested = Signal()
    #: A title was chosen out of the search panel — by click or by Return, which
    #: are the same commit (§9.9).  Carries the ``media_id``, **not** the typed
    #: query: with a row always lit there is no path by which a raw string
    #: leaves this widget, so §9.10's page receives one title and not a search.
    #: **Renamed from ``search_suggestion_chosen`` on 2026-08-25**, because by
    #: then it carried three things that were not searches: the picker's pick,
    #: the full-rail popup's, and — through ``MainWindow`` — Home's See All and
    #: Top 4 legend.  A signal named after one of its senders is a signal that
    #: has to be renamed the second time somebody connects to it.  The three
    #: popups already called their own ``title_chosen``, so the register gains
    #: no word (§16).  Struck: ``search_suggestion_chosen``.
    title_chosen = Signal(str)

    # The highlight band's four intents, relayed unchanged and named exactly as
    # ``HomePage`` names them (§9.7).  Both pages relay all four identically —
    # that identity is the property worth protecting, because the moment one
    # page handles one of them differently the shared row stops being shared.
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
    title_version_requested = Signal(str, str)      # §9.7d

    # State the page holds (§9.8).  Whether it survives leaving the page is
    # still undecided, so it lives here and nowhere else — there is no
    # persistence to accidentally depend on.
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("background: %s;" % theme.SURFACE_PAGE)
        self.setFocusPolicy(Qt.StrongFocus)

        self.subcategory = None                     # None == all TV
        self.filters = {k: None for k, _ in FilterDropdown.ROWS}
        self.hidden = dict(HideDropdown.DEFAULTS)
        self._open_dimension = ""
        # Set after construction by ``MainWindow`` — the page is built before
        # there is anything to put in it, and must render as an empty library
        # rather than refusing to exist.
        self._library = None
        self._result_count = 0
        #: §9.7's claims.  Set by ``MainWindow`` exactly as the library and the
        #: profile are, because it is the third thing both pages read.
        self._tags = None
        #: §17's log — the fourth, and the one this page had no reference to at
        #: all until 2026-08-24 (§19.1a).  Two things read it: the band's
        #: ``Logged`` mark, ``Hide → Logged``, and — since 2026-08-25 — row 9.
        self._log = None
        #: The ranking row 9 was last built from, capped to what a rail holds.
        #: ``()`` and not ``None``: before any build there is no row 9 on
        #: screen, and an empty ranking is exactly what that means.
        self._rated_rank = ()

        band_y = theme.EXPLORE_AXIS_Y - theme.SHAPE_NAV // 2      # 42

        self.source_toggle = SourceToggle(self)
        # Left of the page margin by the label overhang, so that the DIAMONDS
        # land on SP_PAGE.  The widget's own left edge is empty space that a
        # label may grow into; see the class docstring.
        self.source_toggle.move(theme.SP_PAGE - theme.SRC_OVERHANG,
                                theme.SP_PAGE)
        self.source_toggle.source_changed.connect(self._on_source_changed)
        self.source_toggle.subcategory_requested.connect(self._open_subcategories)

        x = theme.SP_PAGE + theme.SRC_W + theme.SP_2XL              # 170
        self.filter_button = HexButton("Filter", "filter", theme.FILTER_W, parent=self)
        self.filter_button.move(x, band_y)
        self._filter_x = x

        x += theme.FILTER_W + theme.SP_M                            # 350
        self.hide_button = HexButton("Hide", "hide", theme.HIDE_W, parent=self)
        self.hide_button.move(x, band_y)
        self._hide_x = x

        # §21.12 — the way in to the picker, in the 558 px the band leaves
        # between Hide's right edge (502) and the search bar (1060).
        #
        # **It is the one FILLED hexagon in the band, and that is the whole of
        # why it is not a third outline.**  Filter and Hide narrow what you are
        # looking at; this one ends the looking.  Three outlines side by side
        # would read as three filters.
        #
        # **No glyph**, like Manage Data's four label-only buttons and both
        # page tabs.  There are six glyphs, none of them means "pick", and
        # inventing a seventh to fill a pill is how a set of six that all do
        # work becomes a set of seven that do not — which is exactly why the
        # Explore tab's ``compass`` was deleted.
        self.picker_button = HexButton(
            "I CAN'T CHOOSE", None, theme.CHOOSE_HEX_W, parent=self,
            accent=True)
        self.picker_button.move(theme.CHOOSE_HEX_X, band_y)
        self.picker_button.clicked.connect(self.open_picker)

        self.search = SearchBar(self)
        #: Seeded at the reference and re-derived from the window in
        #: ``resizeEvent`` — the bar's right edge is the same edge the rails,
        #: the header rule and the Home button all land on, and every other one
        #: of those follows the frame.
        self._search_x = theme.REF_W - theme.SP_PAGE - theme.SEARCH_W  # 1060
        self.search.move(self._search_x, band_y)
        self.search.query_changed.connect(self._on_search_query)

        self.results = ResultsView(self)
        #: §9.10's band — one title, no rail, above the rails.  A child of the
        #: results *content* and not of the page, so it scrolls with them and
        #: `_layout_rails` can stack it as though it were a row.
        self.title_band = TitleBand(self.results.content)
        self.title_band.geometry_changed.connect(self._layout_rails)
        self.title_band.highlight_opened.connect(
            lambda: self._close_other_highlights(self.title_band))
        self.title_band.watch_requested.connect(self.title_watch_requested)
        self.title_band.start_over_requested.connect(
            self.title_start_over_requested)
        self.title_band.watchlist_toggled.connect(self.watchlist_toggled)
        self.title_band.person_requested.connect(self.person_requested)
        self.title_band.log_entry_requested.connect(
            self.title_log_entry_requested)
        self.title_band.tag_toggled.connect(self.title_tag_toggled)
        self.title_band.tags_requested.connect(self.title_tags_requested)
        self.title_band.picture_chosen.connect(self.title_picture_chosen)
        self.title_band.picture_discarded.connect(self.title_picture_discarded)
        self.title_band.version_requested.connect(self.title_version_requested)
        self.title_band.highlight.set_detail_for(self.title_detail)
        self.title_band.set_tags_for(self.title_tags)
        self.title_band.set_logged_for(self.title_logged)
        self.title_band.set_strip_source_for(self.title_strip_source)
        self.home_button = HomeButton(self)
        self.home_button.clicked.connect(self.home_requested)

        #: The two modal surfaces this page raises itself.  Built on first use
        #: and kept, like the other four (§6) — and **held here rather than on
        #: ``MainWindow``**, unlike Home's See All, because both are answers to
        #: *this page's* current query and neither outlives it.
        self._full_rail = None          # a rail unrolled, any rail — §9.13
        self._picker = None             # `I CAN'T CHOOSE` — §21
        #: What resolves the full-rail popup's pictures — set by ``MainWindow``
        #: through ``set_popup_pictures_for``, which says why the page cannot
        #: answer this itself.  ``None`` until then, and ``_open_full_rail``
        #: falls back to the row's own views.
        self._popup_pictures_for = None

        self._build_menus()
        self._profile = None            # for the band alone — see set_profile
        #: The account the rails were last built for.  Decision 2's whole
        #: mechanism: ``profile_changed`` fires on every pause during playback
        #: and on a swap, and this page has to treat those differently.
        self._account_id = ""
        self._rail_rows = []            # the WIDGETS; ``_rails`` is the data,
        self._rails = []                # one per row (``rails()``).  Two names
        self.apply_filters()            # two words apart on purpose (§16.7)

        self.filter_button.clicked.connect(
            lambda: self._toggle_menu(self.filter_menu, self.filter_button,
                                      self._filter_x))
        self.hide_button.clicked.connect(
            lambda: self._toggle_menu(self.hide_menu, self.hide_button,
                                      self._hide_x))

    # ----------------------------------------------------------- the library
    def set_library(self, library):
        """Hand the page its data source.  Called once, by ``MainWindow``.

        The page connects ``library_changed`` itself rather than the window
        relaying it: the window knows *when* the library moved, and only the
        page knows that a republish invalidates its rails **and** its four
        option lists.  A relay would have to know both.

        The old library is disconnected first.  "Called once" is a claim about
        today's ``MainWindow``, not a property of this method — and a second
        call that merely added a connection would run ``apply_filters`` twice
        per republish, which looks like nothing at all until a rail flickers.
        """
        if self._library is not None:
            self._library.library_changed.disconnect(self.apply_filters)
        self._library = library
        if library is not None:
            library.library_changed.connect(self.apply_filters)
        self.apply_filters()

    def set_tags(self, tags):
        """Hand the page the claims file — ``MainWindow``, once, like the rest.

        The page connects ``tags_changed`` itself for ``set_library``'s reason:
        the window knows *when* a claim moved and only the page knows what that
        costs it.
        """
        if self._tags is not None:
            self._tags.tags_changed.disconnect(self._on_tags_changed)
        self._tags = tags
        if tags is not None:
            tags.tags_changed.connect(self._on_tags_changed)
        for row in self._rail_rows:
            row.set_tags_for(self.title_tags)
        self.apply_filters()

    # --------------------------------------------------------------- the log
    def set_logs(self, log):
        """Hand the page §17's log — ``MainWindow``, once, like the rest.

        This page held no reference to it at all until 2026-08-24, which is why
        the band's ``Logged`` mark sat hollow over every title here (§19.1a).
        The page connects ``log_changed`` itself for ``set_library``'s reason.

        The old log is disconnected first, for ``set_library``'s other reason.
        """
        if self._log is not None:
            self._log.log_changed.disconnect(self._on_log_changed)
        self._log = log
        if log is not None:
            log.log_changed.connect(self._on_log_changed)
        for row in self._rail_rows:
            row.set_logged_for(self.title_logged)
        self._on_log_changed()

    def _on_log_changed(self):
        """An entry was written or removed.  Repaint — or rebuild, if the flag
        is on.  It is ``_on_tags_changed``'s split, with the flag in place of
        *shadow*, and for the identical reason.

        With ``Hide → Logged`` **off**, nothing about the query moved: the only
        thing on this page that shows the log is the open band's one mark, and
        rebuilding five rails to repaint a hexagon would reshuffle the page.

        With it **on**, writing an entry is exactly what makes a title leave —
        which is the same receipt the Modify mark gives, and the proof the
        clause reached the query rather than only the file.  The band goes with
        the tile; the count drops by one.
        """
        # **Row 9 reads the log too, since 2026-08-25, and it is a rail rather
        # than a mark** — a rating written from the band changes which titles
        # *Your highest rated* holds, and no repaint can show that.  So the
        # rebuild is no longer decided by the flag alone: it also happens when
        # the ranking actually moved.  Rating a film for the first time moves
        # it; editing the prose of an entry does not, and neither does logging
        # one without stars.  Comparing the two tuples costs nothing and buys
        # the property the docstring above is protecting — the page does not
        # reshuffle unless something on it is genuinely different.
        moved = self._rated_rank_now() != self._rated_rank
        if not self.hidden["logged"] and not moved:
            self.refresh_logged()
            return
        reopen = self._open_media_id()
        self.apply_filters()
        if reopen:
            self._reopen(reopen)

    def title_logged(self, media_id: str) -> bool:
        """Has this title got an entry — identical to ``HomePage.title_logged``,
        and identical on purpose (§9.7).

        ``is_logged`` and not ``logged_library_ids``: truthful per title,
        manual entries included.  The excluding one is what ``Hide → Logged``
        wants, and the two have two names for that reason (Decision 1, §19.1).
        """
        if self._log is None or self._profile is None or not media_id:
            return False
        return self._log.is_logged(self._profile.live_account_id(), media_id)

    def logged_library_ids(self) -> frozenset:
        """The live account's logged ids that name a library title.

        The set half of the pair ``title_logged`` is the callable half of.  Two
        readers: the suggestion panel's mark, and ``Hide → Logged``, which is
        why it is a method here rather than a line inside either.
        """
        if self._log is None or self._profile is None:
            return frozenset()
        return self._log.logged_library_ids(self._profile.live_account_id())

    def refresh_logged(self):
        """Repaint the open band's ``Logged`` mark.  Never rebuild."""
        for row in list(self._rail_rows) + [self.title_band]:
            row.refresh_logged()

    def _on_tags_changed(self, tag_name: str):
        """A claim moved.  Rebuild, or repaint — and the difference matters.

        **A shadow tag changes what the query returns**, so the page is rebuilt
        and the title leaves under the cursor.  That is the whole point of the
        control: with Hide → Adult marked (the default), marking a title Adult
        removes it from the page, the count drops by one, and the band goes
        with the tile.  The disappearance is the receipt, and it is the only
        feedback the tick needs.

        A **plain** tag changes nothing any query can see, so rebuilding five
        rails would throw the open band away to redraw one diamond.  The band
        refreshes in place instead and the menu stays up, so a second tag can
        be set without reopening it.

        **An IMDb genre is structural too, since 2026-08-24 (§20).**  The
        rails, the count and the Filter list all read claims on it now, so a
        title added to Western must appear in the Western rail on the tick that
        added it.  The page asks ``is_structural`` rather than ``is_shadow``:
        the two were the same question until the genre axis started reading
        this file, and a page still asking the old one would set a genre and
        redraw the old rails — which reads as a control that did nothing.
        """
        structural = (
            not tag_name
            or (self._tags is not None and self._tags.is_structural(tag_name)))
        if not structural:
            for row in list(self._rail_rows) + [self.title_band]:
                row.refresh_tags()
            return
        reopen = self._open_media_id()
        self.apply_filters()
        if reopen:
            self._reopen(reopen)

    def _open_media_id(self) -> str:
        """Which title the open band is describing, if any.  ``HomePage`` has
        the same pair, and for the same reason — a rebuild must not silently
        reopen the neighbour."""
        for row in self._rail_rows:
            media_id = row.open_media_id()
            if media_id:
                return media_id
        return ""

    def _reopen(self, media_id: str):
        """Put the band back on the same TITLE, by id and never by index.

        A title that no longer passes the query simply does not come back,
        which is the honest answer to having just hidden it.
        """
        for row in self._rail_rows:
            for tile in row.tiles:
                if getattr(tile.item, "media_id", None) == media_id:
                    row.set_open(tile.index)
                    return

    def title_tags(self, media_id: str):
        """What the band's Modify mark and menu paint from.

        Folded together here rather than in ``UserTags`` for ``title_detail``'s
        reason: the claims and the menu's ranking are two different questions,
        and the page is the one object that holds everything both need.
        """
        if self._tags is None:
            return None
        return TagView(claims=self._tags.claims(media_id),
                       rows=self._tags.menu_rows(media_id))

    def title_strip_source(self, media_id: str, file_ids=()):
        """Which file the band's five frames are cut from — ``HomePage``'s
        method of the same name, and being the SAME method is the property
        §9.7 protects: both pages relay every band seam identically."""
        if self._library is None or not media_id:
            return None
        return self._library.strip_source(media_id, file_ids)

    # ------------------------------------------------------------- the query
    def _current_query(self) -> LibraryQuery:
        """The four pieces of page state (§9.8) as one library query.

        **This is the only place ``movies`` becomes ``movie``.**  The toggle
        answers in the UI's word and the column is spelled in the data's; they
        differ by one character, which is exactly the kind of difference that
        gets typed wrong somewhere far from here.  One boundary converts it.

        **``genre`` is on the query now** (§9.13, 2026-08-25).  It used to be
        absent, because §9.7 made it structural and a genre filter was
        expressed by asking for one rail instead of five.  A genre is now a
        *mode*: it rebuilds the page out of that genre's own labels, with all
        nine rows scoped to it — so it is a clause, and it is the clause every
        read already shares.
        """
        return LibraryQuery(
            media_kind="tv" if self.source_toggle.source() == "tv" else "movie",
            tv_category=self.subcategory,
            genre=self.filters["genre"] or None,
            decade=decade_value(self.filters["year"] or ""),
            runtime_band=self._band_of(self.filters["length"] or ""),
            country=self.filters["country"],
            language=self.filters["language"],
            hide_adult=bool(self.hidden["adult"]),
            hide_non4k=bool(self.hidden["non4k"]),
            hide_logged=bool(self.hidden["logged"]),
            # §17's log, reaching a query at last (§19.5).  **Sorted**, because
            # ``LibraryQuery`` equality is what ``option_scope`` turns on and a
            # frozenset's iteration order varies per process — see the field's
            # own comment.  The flag and the ids are separate on purpose: the
            # flag is this page's state and the ids are the file's contents.
            logged_ids=tuple(sorted(self.logged_library_ids())),
            # The household's claims about ``is_adult`` (§9.7).  Two id lists
            # rather than a column on ``matched_title``: the file holds only
            # disagreements, so this is tens of strings, and a marker column
            # would be destroyed by the next Match.
            tag_adult_yes=(self._tags.claimed_ids(user_tags.ADULT)
                           if self._tags is not None else ()),
            tag_adult_no=(self._tags.denied_ids(user_tags.ADULT)
                          if self._tags is not None else ()),
        )

    def hide_scope(self) -> LibraryQuery:
        """The page's world with its filters cleared, for a surface that is
        NOT this page — §9.11's person popup, today.

        ``option_scope()`` of the live query, so it carries the source, the
        TV subcategory, the three hide flags and the household's Adult claims,
        and none of Filter's dimensions.  The window asks this rather than
        reading ``hidden`` itself because the claims travel with the flag
        (``LibraryQuery.tag_adult_yes`` says why), and a scope built from the
        flag alone would hide what IMDb marks and not what Ian marked.

        **This page's Hide → Adult is the app's only adult switch.**  Home hides
        Adult unconditionally (§9.12) and has no control; the Top 4 picker and
        the Log page's picker take no scope (§9.9).  So a popup raised from any
        page obeys this mark, which is the one place the user can change it.
        """
        return self._current_query().option_scope()

    def _rail_specs(self, query):
        """This week's nine rows — ``RailPool``, and nothing decided here.

        The method that used to answer *five genre rails, or exactly one when
        Genre is filtered* (§9.7).  Both halves of that are gone: the five were
        the arbitrariness the user objected to, and the "exactly one" was the
        narrowing they objected to.

        **The page still does not decide anything**, which is the property
        worth keeping from the old version: it hands over its query and gets
        back specs.  Which nine rows exist, which of them rotate, and what this
        week's cards are is ``rail_pool``'s, and the deck's memory is the
        profile's.
        """
        if self._library is None:
            return []
        # ``rated_ids`` is row 9's ranking, and it is handed over as a callable
        # for the reason every user-data seam in this app is: `rail_pool` reads
        # the library and must not learn that `user_log.db` exists (§14).  The
        # page already holds the log — it is what `title_logged` and
        # `logged_library_ids` answer from.
        return RailPool(self._library, self._profile,
                        rated_ids=self._rated_library_ids).edition(
            query, self.filters["genre"] or None)

    def _rated_library_ids(self, account_id: str) -> tuple:
        """Row 9's ranking for one account, or ``()`` before the log exists.

        A method rather than a bound `WatchLogs` attribute so that a page built
        before `set_logs` — which is every page, for the first moments of a
        boot — answers empty instead of raising.  `RailPool` treats empty as
        "no row 9", and the rail is simply not offered.
        """
        if self._log is None or not account_id:
            return ()
        # One log at a time: ranking films against shows would break ties on
        # two numberings that have nothing to do with each other.
        kind = "tv" if self.source_toggle.source() == "tv" else "movie"
        return self._log.for_kind(kind).rated_library_ids(account_id)

    def _rated_rank_now(self) -> tuple:
        """Row 9's ranking as it stands, cut to what a rail can hold.

        Cut, because the comparison in ``_on_log_changed`` is about *what the
        page would draw*: rating a 41st film below the cap changes the list and
        changes nothing on screen, and a rebuild for that would be the
        reshuffle the flag split exists to avoid.
        """
        account = (self._profile.live_account_id()
                   if self._profile is not None else "")
        return self._rated_library_ids(account)[:RAIL_CAP]

    # ------------------------------------------------------------- the menus
    def _build_menus(self):
        self.hide_menu = HideDropdown(self)
        self.hide_menu.set_marks({k for k, v in self.hidden.items() if v})
        self.hide_menu.row_clicked.connect(self._on_hide_row)

        self.filter_menu = FilterDropdown(self)
        self.filter_menu.row_hovered.connect(self._on_dimension_hovered)
        # Click does what hover does.  A cascade that only responds to hover is
        # unreachable from the keyboard and awkward on a trackpad.
        self.filter_menu.row_clicked.connect(self._on_dimension_hovered)
        self.filter_menu.entered.connect(self._cancel_submenu_close)

        self.filter_sub = FilterOptionDropdown(self)
        self.filter_sub.row_clicked.connect(self._on_filter_option)
        self.filter_sub.entered.connect(self._cancel_submenu_close)
        self.filter_sub.row_hovered.connect(
            lambda key: self._cancel_submenu_close() if key else
            self._schedule_submenu_close())

        self.subcat_menu = TVSubcategoryDropdown(self)
        self.subcat_menu.row_clicked.connect(self._on_subcategory)

        # The suggestion panel is the search bar's, but a child of the PAGE:
        # inside a 56 px hexagon it would be clipped to nothing.  It takes the
        # bar's own width so the two read as one control.
        self.suggest_menu = TitleSuggestionMenu(theme.SEARCH_W, self)
        self.suggest_menu.suggestion_chosen.connect(self._on_suggestion_chosen)
        self.search.set_menu(self.suggest_menu)

        # Hover-open costs a timer.  Without it, the diagonal path from a
        # dimension row to its submenu leaves the parent panel for a frame and
        # the submenu closes under the pointer — the one thing §9.4 warns a
        # hand-built cascade has to solve.
        self._sub_timer = QTimer(self)
        self._sub_timer.setSingleShot(True)
        self._sub_timer.setInterval(theme.MENU_HOVER_MS)
        self._sub_timer.timeout.connect(self._close_submenu)

        # The suggestion panel is in ``_menus``, so click-away, Escape and
        # opening Filter or Hide all dismiss it with no code of their own.
        self._menus = (self.hide_menu, self.filter_menu, self.filter_sub,
                       self.subcat_menu, self.suggest_menu)

    def _toggle_menu(self, menu, opener, x, y=None):
        """Open ``menu`` at ``opener``'s left edge, ``SP_SM`` below it.

        ``x`` is passed rather than read off the opener because the TV
        subcategory panel hangs from the source toggle's page-margin edge, not
        from the widget that was clicked inside it.

        ``y`` is passed for the same panel, and for a sharper reason: the
        toggle's height is now partly a font measurement, so deriving the
        panel's y from it would move a page coordinate between machines.  It
        takes ``EXPLORE_SUBCAT_Y`` instead.  Filter and Hide hang off 56 px
        hexagons and keep the rule.
        """
        if menu.isVisible():
            self.close_menus()
            return
        self.close_menus()
        if y is None:
            y = opener.y() + opener.height() + theme.SP_SM
        menu.set_max_height(self._room_below(y))
        menu.move(x, y)
        menu.show()
        menu.raise_()
        if isinstance(opener, HexButton):
            opener.set_active(True)

    def _room_below(self, y: int) -> int:
        """How tall a panel opening at ``y`` may be and still fit the page.

        Measured off the page's live height rather than ``REF_H``: this is one
        of the few things on Explore that legitimately tracks the frame, because
        a taller window really does have room for more rows.  ``SP_PAGE`` at the
        foot so a panel never sits flush against the frame.
        """
        return max(0, self.height() - y - theme.SP_PAGE)

    # --------------------------------------------------------------- search
    def _on_search_query(self, text: str):
        """A keystroke.  Ask the library, and show or hide the panel — §9.9.

        Synchronous, with no debounce timer, and that is a measurement rather
        than an omission: the library is 4,243 titles and ``suggest_titles``
        answers in about 2 ms, so a timer would add latency to hide nothing.
        **This is only true while search is owned-only.**  Covering the
        catalogue means 2.8 million rows with no index on ``title`` — three
        seconds a keystroke — and that change is a thread and a debounce, not
        a wider ``LIKE`` (§9.10).

        The panel is scoped by ``_current_query``: the source toggle and the
        hide flags apply, Filter's dimensions do not.  ``suggest_titles`` says
        why.
        """
        items = ()
        if self._library is not None:
            items = self._library.suggest_titles(text, self._current_query())
        if not items:
            self.suggest_menu.hide()
            return
        y = self.search.y() + self.search.height() + theme.SP_SM
        # Height before rows: ``set_items`` lights row 0 and scrolls it into
        # view, which needs to know how tall the panel is allowed to be.
        self.suggest_menu.set_max_height(self._room_below(y))
        self.suggest_menu.set_items(items)
        # The mark the Log page's own picker has always drawn, in the third of
        # the three places that were missing it (§19.6).  ``logged_library_ids``
        # and not ``is_logged``: this is one question about eight rows, not
        # eight questions about one title each.
        logged = self.logged_library_ids()
        self.suggest_menu.set_markable(True)
        self.suggest_menu.set_marks({i.media_id for i in items
                                     if i.media_id in logged})
        self.suggest_menu.move(self._search_x, y)
        self.suggest_menu.show()
        self.suggest_menu.raise_()

    def _on_suggestion_chosen(self, media_id: str):
        """Commit.  The panel closes and the page hands the id upward.

        The field keeps its text.  Clicking a suggestion is **not** an
        autocomplete — it does not fill the bar — so there is nothing to write
        back, and a cleared field would throw away a query the user may want to
        return to.
        """
        self.suggest_menu.hide()
        self.title_chosen.emit(media_id)

    def close_menus(self):
        for m in self._menus:
            m.hide()
        self._open_dimension = ""
        self.filter_button.set_active(False)
        self.hide_button.set_active(False)

    # ---------------------------------------------------------------- hide
    def _on_hide_row(self, key: str):
        self.hidden[key] = not self.hidden[key]
        self.hide_menu.set_marks({k for k, v in self.hidden.items() if v})
        # Adult and Non-4K are columns on ``matched_title`` and go through the
        # same query as everything else.  **Logged is carried and not applied**:
        # it answers from ``UserProfile``, and §10.2 says to subtract it in
        # Python rather than ``ATTACH`` a profile to the library.  Marking it
        # today therefore does nothing, which is a gap, not a bug.
        self.apply_filters()

    # -------------------------------------------------------------- filter
    def _on_dimension_hovered(self, key: str):
        if not self.filter_menu.isVisible():
            return
        if not key:
            self._schedule_submenu_close()
            return
        self._cancel_submenu_close()
        if key == self._open_dimension:
            return
        self._open_dimension = key
        options = self._options_for(key)
        # Key and label are the same string for all four dimensions, Year
        # included: ``1990s`` is stored as the mark and read back to the integer
        # 1990 by ``decade_value``.  Two spellings would need a lookup on every
        # comparison in this file, for no gain.
        self.filter_sub.set_rows([(o, o) for o in options])
        self.filter_sub.set_marks(
            {self.filters[key]} if self.filters[key] else set())

        i = [k for k, _ in FilterDropdown.ROWS].index(key)
        # The submenu's first row lines up with the row that opened it.
        y = self.filter_menu.y() + i * theme.MENU_ROW_H
        self.filter_sub.set_max_height(self._room_below(y))
        self.filter_sub.move(self.filter_menu.x() + self.filter_menu.width(), y)
        self.filter_sub.show()
        self.filter_sub.raise_()

    def _options_for(self, dimension: str) -> list:
        """One dimension's live option list — §9.4, "derived from the data".

        Scoped through ``option_scope()``, so the list answers "what could I
        filter this view by", not "what is left after the filters I have already
        set".  ``Library`` documents why that boundary sits where it does.

        Year is the one exception §9.4 names and the only one: the other three
        list distinct values, Year buckets into decades.  Nothing here has to
        remember that, because ``decade`` is stored at match time (§10.2) — the
        library returns integers already sorted chronologically and the ``s``
        goes on at display time.
        """
        if self._library is None:
            return []
        scope = self._current_query().option_scope()
        if dimension == "year":
            return [decade_label(d) for d in self._library.decade_options(scope)]
        if dimension == "genre":
            return self._library.genre_options(scope)
        if dimension == "country":
            return self._library.country_options(scope)
        if dimension == "language":
            return self._library.language_options(scope)
        if dimension == "length":
            # **The one dimension whose options are NOT a live query**, and the
            # exception is honest rather than lazy: the four bands are a
            # partition of the minute axis, so "which bands exist" has the same
            # answer on every library — unlike a genre, a country or a decade,
            # which exist only if something carries them.  Offering a band that
            # currently matches nothing is a filter that returns nothing, which
            # is exactly what the other four lists are scoped to avoid — so the
            # bands ARE scoped, by asking the library to count each.
            return [label for key, label, _lo, _hi in RUNTIME_BANDS
                    if self._library.count(replace(scope, runtime_band=key))]
        return []

    @staticmethod
    def _band_of(label: str):
        """A `Length` submenu row back to the key ``LibraryQuery`` stores.

        The submenu carries **labels** because that is what every other
        dimension's rows are, and the page's ``filters`` dict holds what the
        submenu handed it.  Year does the same thing through ``decade_value``;
        this is that function for the fifth dimension.
        """
        for key, band_label, _lo, _hi in RUNTIME_BANDS:
            if band_label == label:
                return key
        return None

    def _schedule_submenu_close(self):
        if self.filter_sub.isVisible():
            self._sub_timer.start()

    def _cancel_submenu_close(self):
        self._sub_timer.stop()

    def _close_submenu(self):
        self.filter_sub.hide()
        self._open_dimension = ""

    def _on_filter_option(self, value: str):
        dim = self._open_dimension
        if not dim:
            return
        # Single-select, and clicking the active option clears the dimension.
        self.filters[dim] = None if self.filters[dim] == value else value
        self.filter_sub.set_marks(
            {self.filters[dim]} if self.filters[dim] else set())
        self.filter_menu.set_marks(
            {k for k, v in self.filters.items() if v})
        self.apply_filters()

    # ------------------------------------------------------------- source
    def _on_source_changed(self, source: str):
        self.close_menus()
        # §9.1: switching source resets the subcategory, and §9.4: the option
        # lists are rebuilt, because the other file's values match nothing here.
        self.subcategory = None
        self.subcat_menu.set_marks(set())
        self.filters = {k: None for k, _ in FilterDropdown.ROWS}
        self.filter_menu.set_marks(set())
        self.apply_filters()

    def _open_subcategories(self):
        self._toggle_menu(self.subcat_menu, self.source_toggle, theme.SP_PAGE,
                          theme.EXPLORE_SUBCAT_Y)

    def _on_subcategory(self, key: str):
        # One at a time, and clicking the selected one clears it back to all TV.
        # There is no fourth "All" row: the same gesture that clears a filter
        # dimension clears this, so the page has one rule rather than two.
        self.subcategory = None if self.subcategory == key else key
        self.subcat_menu.set_marks({self.subcategory} if self.subcategory else set())
        self.apply_filters()

    # -------------------------------------------------------------- rails
    def apply_filters(self):
        """§9.5's one funnel: source → subcategory → filters → hide → rails.

        Everything on this page ends here, and that is the point — §9.5 warns
        that controls doing their own filtering will fight, and names the exact
        case (choosing Anime after marking Non-4K silently dropping the 4K
        restriction).  The order in the docstring is the order the query applies
        the clauses; **hide is applied last and wins**, so a Genre filter can
        never surface an adult title while Adult is marked.

        Rails that come back empty are **dropped, not drawn** (§9.7): an empty
        labelled strip claims the library has a Westerns section and nothing in
        it, which is a different and wronger statement than saying nothing.

        Every control change rebuilds every rail from scratch.  That is a few
        indexed queries over a few thousand rows and it keeps this method the
        only thing that has to be correct — a partial update would need to know
        which of the four kinds of state it was reacting to.
        """
        self._prune_filters()
        query = self._current_query()
        rails = []
        if self._library is not None:
            rails = [self._library.rail(spec, query)
                     for spec in self._rail_specs(query)]
            # **The floor is applied HERE and nowhere below it**, and that is
            # §9.13's rule in the one place it belongs: *a rail the page offers
            # unprompted must hold at least six titles; a rail the user asked
            # for has no floor at all.*  This method is the page offering rails
            # unprompted.  Nothing in ``library.py`` or ``rail_pool.py`` drops
            # a short rail, so a person popup's one-tile grid (§9.11) is
            # untouched by this line — which is exactly the asymmetry the rule
            # wants and which a floor pushed down a layer would destroy.
            #
            # Six is geometry, not quality: three tiles fill 40% of the track
            # with both chevrons disabled, which reads as a rail that failed to
            # load rather than as a short one.
            # An unfloored rail still has to hold SOMETHING: the collection
            # (§9.14) is unfloored because it was asked for by name, but on a
            # page whose scope leaves none of it — Hide → Logged over a fully
            # logged list, a genre it has one film in — a labelled empty
            # strip is the thing §9.7 forbids.  ``everything`` is never empty
            # (``RailPool`` builds it only over a positive count), so this
            # changes nothing for it.
            rails = [r for r in rails
                     if len(r) >= RAIL_FLOOR
                     or (not r.spec.floored and len(r))]
            # Counted separately, and not as the sum of the rails.  A title can
            # legitimately be on three of them — the ninth row and the seventh
            # may now hold the same film, which since 2026-08-25 is a true
            # thing about it rather than an artefact — so the sum answers no
            # question anybody asked.  This counts distinct titles matching the
            # query, which is what the words next to it claim.
            self._result_count = self._library.count(query)
        else:
            self._result_count = 0
        self._rebuild_rails(rails)
        # What row 9 was built from, so ``_on_log_changed`` can tell a rating
        # that moved the rail from one that did not.  Set AFTER the build and
        # from the same read, so the two can never drift.
        self._rated_rank = self._rated_rank_now()
        self.update()

    def _open_full_rail(self, rail, row):
        """A rail's head, opened into everything behind it — §9.13.

        **This page raises its own popup, and ``HomePage`` does not.**  The two
        are not inconsistent, they are answering different questions.  Home's
        See All is over a rail that IS the profile, so ``MainWindow`` — which
        owns the profile — hands that popup its list.  These rails are answers
        to *this page's* query, so the page that asked opens them.

        Two cases, and ``rail.is_capped`` decides which:

        * **A capped rail.**  The row holds forty of six hundred *on purpose*,
          so its tiles are exactly what must not be reused, and the only thing
          that can answer is the library — same spec, same query, no limit, so
          the grid is the rail with the cap taken off and nothing else changed.
        * **Every other rail** — one whose whole set fits in forty.
          ``row.items()`` is the whole rail: a row builds a tile for every
          item and shows seven, so the grid is the row unrolled, which is
          Home's own argument (§9.12) — no second query, and no path by which
          the popup and the rail can describe a title differently.

        Until 2026-09-27 a third case sat in the second: the rank-defined
        kinds (``recent``, ``famous``, ``rated_by_you``) were never marked
        capped, so their See all opened the forty already on the track.
        ``RAIL_KINDS`` records why that was deleted; from here it is simply
        the first case, because ``rail_total`` now counts them.

        Until 2026-09-20 only the first case existed, because only a capped
        rail had the action at all; ``TileRow.from_rail`` records why every
        rail has one now.  ``row`` is bound with ``rail`` in ``_rebuild_rails``
        rather than looked up by title here, because two rails may print one
        word and the row that was pressed is the row that was pressed.

        **Pictures ride with the items** (§24.4), and until 2026-09-20 none
        did: nothing handed this popup ``picture_views`` and
        ``MainWindow._picture_grids`` did not know it existed, so it opened as
        washes over a rail of frames — the third grid, missed when the other
        two were fixed on 2026-09-03.  ``_popup_pictures_for`` is the window's
        own resolver when it has been set (``set_popup_pictures_for`` says why
        the page cannot do this job), and ``row.pictures()`` before then — the
        row's views are right for every title the row draws, and before the
        window has wired the seam there is nothing else to ask.

        ``remove`` is never offered: these are the library's rails and there is
        nothing in one to remove.
        """
        if rail.is_capped:
            if self._library is None:
                return
            # **-1, which SQLite reads as "no limit"** — and not a large
            # number.  A number here would be a silent cap: the popup's count
            # line would print what it holds and nobody would ever learn that
            # the eight hundred and first title had been dropped.  §9.13
            # forbids exactly that.
            items = self._library.rail(rail.spec, self._current_query(),
                                       limit=-1).items
        else:
            items = row.items()
        views = (self._popup_pictures_for(row, items)
                 if self._popup_pictures_for is not None
                 else row.pictures())
        if self._full_rail is None:
            self._full_rail = SeeAllPopup(self)
            self._full_rail.closed.connect(self._full_rail.hide)
            self._full_rail.title_chosen.connect(self.title_chosen)
        self._full_rail.setGeometry(self.rect())
        self._full_rail.open_on(rail.spec.rail_title, items,
                                self.watchlist_ids(), picture_views=views)
        self._full_rail.show()
        self._full_rail.raise_()
        self._full_rail.setFocus()

    def open_picker(self):
        """`I CAN'T CHOOSE` — §21, the app's sixth modal surface.

        Built on first use and kept, like the other five (§6).  **It inherits
        the source and nothing else** (§21.13, settled 2026-08-25): decade,
        country, language and genre do not travel, because a picker that
        inherited all of them would have an odometer nobody could explain, and
        one that inherited none would ignore the page it was raised from.

        The popup **writes nothing**.  ``title_chosen`` goes up the same signal
        the search panel's commit uses, and arrives where that one arrives —
        which is §9.10's open question and not this method's.
        """
        if self._library is None:
            return
        if self._picker is None:
            self._picker = ChoosePopup(self)
            self._picker.closed.connect(self._picker.hide)
            self._picker.title_chosen.connect(self.title_chosen)
            self._picker.set_library(self._library)
        self._picker.set_logged_ids(tuple(sorted(self.logged_library_ids())))
        self._picker.set_watchlist_ids(tuple(sorted(self.watchlist_ids())))
        self._picker.setGeometry(self.rect())
        self._picker.open_on(
            "tv" if self.source_toggle.source() == "tv" else "movie",
            self._current_query())
        self._picker.show()
        self._picker.raise_()
        self._picker.setFocus()

    def _prune_filters(self):
        """Drop any filter whose value this scope no longer offers.

        **This closes a state the page could otherwise not get out of.**  Only
        the *source* toggle clears the filters (§9.1); a subcategory does not,
        and neither does a hide flag — but both narrow ``option_scope``, so a
        filter set before them can end up marked as active with no row in the
        submenu to click and unset it.  Reached by TV → Genre → Western → Anime:
        zero results, zero rails, "Genre" lit in the Filter panel, and nothing
        anywhere to turn it off.

        Pruning rather than clearing everything, because a subcategory is a
        narrowing *within* a source and not a change of one: a Country filter
        that still matches something has no reason to be thrown away because the
        Genre filter stopped applying.

        Costs one option query per *set* filter, so nothing at all in the usual
        case where none is.
        """
        if self._library is None:
            return
        cleared = False
        for dimension in [k for k, _ in FilterDropdown.ROWS]:
            value = self.filters[dimension]
            if value and value not in self._options_for(dimension):
                self.filters[dimension] = None
                cleared = True
        if not cleared:
            return
        self.filter_menu.set_marks({k for k, v in self.filters.items() if v})
        if self._open_dimension:
            held = self.filters[self._open_dimension]
            self.filter_sub.set_marks({held} if held else set())

    def rails(self) -> tuple:
        """The ``Rail`` each row was built from, in row order — the data
        beside ``_rail_rows``' widgets.

        Kept rather than re-queried because the question a caller asks of a
        ``Rail`` — is it capped, what is its true total — is a fact about
        **what is on screen**, and a fresh query could answer differently
        (``RailPool`` re-deals).  It is not a cache of the library: the list
        is replaced with the rows on every rebuild and read to avoid nothing.
        ``_open_full_rail`` reads the same objects through its lambda; this is
        the same fact, reachable without pressing a head.
        """
        return tuple(self._rails)

    def _rebuild_rails(self, rails):
        for r in self._rail_rows:
            r.setParent(None)
            r.deleteLater()
        self._rail_rows = []
        self._rails = []
        for rail in rails:
            row = TileRow.from_rail(rail, parent=self.results.content,
                                    detail_for=self.title_detail,
                                    tags_for=self.title_tags)
            row.set_logged_for(self.title_logged)
            row.set_strip_source_for(self.title_strip_source)
            row.geometry_changed.connect(self._layout_rails)
            row.highlight_opened.connect(
                lambda r=row: self._close_other_highlights(r))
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
            row.version_requested.connect(self.title_version_requested)
            # A tile accepts its own press, so the page never sees it and the
            # click-away dismissal below would not fire.  Dismiss here instead.
            row.tile_clicked.connect(self.close_menus)
            # §9.13's "the head opens all of them" — and since 2026-09-20 every
            # rail has the head action, capped or not (``TileRow.from_rail``
            # says why).  The guard is therefore NOT a test of the cap: it is
            # for a caller that passed ``action_label_right=None`` and built a
            # head with nothing to connect.  Both the ``Rail`` and the row are
            # bound, because the popup needs the data (``is_capped`` chooses
            # the path) and the widget (its tiles ARE an uncapped rail).
            if row.action_right is not None:
                row.action_right_clicked.connect(
                    lambda rail=rail, row=row: self._open_full_rail(rail, row))
            # **A rail is born at ``CONTENT_W`` and nothing else will tell it
            # otherwise.**  ``ResultsView.resizeEvent`` widens the rails that
            # exist when the window changes; a rail built AFTER that — any
            # Movies/TV switch, filter, Hide or genre pick on a maximised
            # window — arrived at 1360 in a wider frame, head rule and
            # chevrons stopped short.  ``HomePage.add_row`` has always done
            # this; Explore's rebuild never did.
            row.set_row_width(self.results.content.width())
            row.show()
            self._rail_rows.append(row)
            self._rails.append(rail)
        # A rail built after a profile write has to be told what the others
        # already know, or a rebuild would silently clear every chip.
        self.refresh_watchlist()
        # §24.  The rails are the page's answer to "what is on screen", so this
        # is where the queue is told — after every rebuild, and only after one.
        self.refresh_pictures()
        self._layout_rails()

    def set_profile(self, profile):
        """Whose watchlist and resume positions this page shows.

        **This page never rebuilds its rails on a profile write, and that part
        of the original decision is unchanged.** ``HomePage`` rebuilds two
        rails because its rails *are* the profile; these are the library's, and
        a write happens on every pause during playback — re-sampling five genre
        rails on each one would reshuffle the page under the user.  That is as
        true as it ever was.

        What changed is the clause the refusal rested on.  It said the page was
        being asked to move "for a fact it does not show", and that was a
        CONDITION rather than a principle: since §9.12 the tile chip reads the
        watchlist, so this page shows that fact on up to a hundred tiles at
        once, and a page that shows a fact has to keep it current.

        So the connection is a **repaint and not a rebuild** — the distinction
        is the whole of this change.  ``refresh_watchlist`` hands five rows a
        set and an open band one boolean: no query, no hydration, no re-sample,
        no reflow, and not one widget moves.  The resume half is untouched,
        because a resume position still moves on every pause and this page
        still shows nothing about it.

        The old profile is disconnected first, for ``set_library``'s reason.

        **One exception, and it is the whole of Decision 2** (§19.1).  With
        ``Hide → Logged`` live, a *swap* changes the entire id set the query
        subtracts and genuinely does need a rebuild — which is exactly why
        §17.2 has the Log page listening to ``profile_changed`` as well as
        ``log_changed``.  This page had no way to tell a swap from a pause, so
        it gets one: remember ``live_account_id()`` and compare.  Different id
        → rebuild; same id → repaint, exactly as before.  ``set_resume``'s
        per-pause write still cannot reshuffle a rail.
        """
        if self._profile is not None:
            self._profile.profile_changed.disconnect(self._on_profile_changed)
        self._profile = profile
        if profile is not None:
            profile.profile_changed.connect(self._on_profile_changed)
        self._account_id = (profile.live_account_id()
                            if profile is not None else "")
        self.refresh_watchlist()
        self.refresh_logged()

    def _on_profile_changed(self):
        """A profile write.  Repaint — unless the account itself changed."""
        account = (self._profile.live_account_id()
                   if self._profile is not None else "")
        if account != self._account_id:
            self._account_id = account
            # Everything this page shows about the user is now somebody else's:
            # the chips, the band's two marks, and — the reason this branch
            # exists — the set ``Hide → Logged`` subtracts.
            reopen = self._open_media_id()
            self.apply_filters()
            if reopen:
                self._reopen(reopen)
            self.refresh_watchlist()
            self.refresh_logged()
            return
        self.refresh_watchlist()

    def watchlist_ids(self) -> frozenset:
        """Every id on the live account's watchlist — ``HomePage`` has the same
        method and the identity is the point: two pages that answered this
        differently would draw two different sets of bookmarks."""
        if self._profile is None:
            return frozenset()
        return frozenset(r.media_id for r in self._profile.watchlist())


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

        **And on the full-rail popup's grid, when it is up** (2026-09-20).
        ``MainWindow._picture_grids`` lists the two grids the window owns —
        Home's See All and the person popup — and does not know this one,
        which the page owns; so until then a frame that landed while it was
        open reached the rail behind the scrim and not the tile in front of
        it, §9.12's disagreement on screen at once.  Routed from HERE, the
        single-title door, and deliberately **not** from ``apply_pictures``:
        the bulk form blanks every title absent from it and is the answer to
        *this page's rails*, and a capped popup holds titles no rail does.
        A hidden popup is skipped for the reason ``refresh_watchlist`` gives.
        """
        for row in self._picture_rows():
            row.set_picture_for(media_id, view)
        if self._full_rail is not None and self._full_rail.isVisible():
            self._full_rail.grid.set_picture_for(media_id, view)

    def set_popup_pictures_for(self, resolve) -> None:
        """Late-bind what resolves the full-rail popup's pictures —
        ``(row, items) -> {media_id: stills.StillView}``.

        The page cannot answer this itself: the still store is the window's
        (§24.4), and this page holds no data of its own.  And the window
        already owns the one function that does exactly this job for Home's
        popup, ``MainWindow.see_all_pictures`` — the row's own views for every
        title the row draws, so the two surfaces cannot show one title two
        ways; the store's answer for the titles only a capped popup holds;
        and a queue submit, ahead of the page's pending, for the ones with no
        frame yet.  A second copy of that here would be the drift §16 keeps
        recording, and a page that reached into ``MainWindow`` for it would be
        a page calling a window.  ``set_detail_for``'s shape, for
        ``set_detail_for``'s reason: a callable, never the object behind it.
        """
        self._popup_pictures_for = resolve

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
        return tuple(self._rail_rows)

    def refresh_watchlist(self):
        """Repaint the chips, and the open band's diamond.  Never rebuild.

        **And the full-rail popup's grid, when it is up** (2026-09-20).  It is
        a modal over the very rails this repaints and holds ``MediaTile``s of
        its own, so a chip that filled behind the scrim while the same title's
        tile in front of it stayed hollow would be §9.12's disagreement on
        screen at once.  Home's popup gets the same write through
        ``MainWindow.refresh_see_all``; this popup is the page's, so the page
        routes it.  A hidden popup is skipped rather than repainted:
        ``open_on`` rebuilds its tiles and hands them the set again, so a
        stale hidden grid can never be seen.
        """
        ids = self.watchlist_ids()
        for row in list(self._rail_rows) + [self.title_band]:
            row.set_watchlist(ids)
        if self._full_rail is not None and self._full_rail.isVisible():
            self._full_rail.grid.set_watchlist(ids)

    def title_detail(self, media_id):
        """Describe one title for the highlight band — identical to
        ``HomePage.title_detail``, and identical on purpose (§9.7)."""
        if self._library is None:
            return None
        detail = self._library.detail(media_id)
        if detail is None or self._profile is None:
            return detail
        return detail.with_profile(
            in_watchlist=self._profile.in_watchlist(media_id),
            resume_s=self._profile.resume_position(media_id),
            resume_file_id=self._profile.resume_file_id(media_id),
            chosen_version=self._profile.version_choice(media_id))

    def _close_other_highlights(self, keep):
        # §9.7 leaves "does opening one close another" open.  One at a time:
        # two open bands push the rails so far apart that the page stops
        # reading as a set of rails at all.  The rule lives here, on the page,
        # so TileRow still owns the click and no row knows about the others.
        #
        # **The title band is in this list, and joining it cost one line.**
        # §9.10's band and a rail's band are the same object doing the same
        # job, so the rule that stops two rails both being open is already the
        # rule that stops a searched title stacking on top of one — which is
        # why the band was built to look like a row.
        for r in list(self._rail_rows) + [self.title_band]:
            if r is not keep:
                r.close_highlight()

    def show_title(self, media_id: str):
        """Open the band on one title — §9.10, and every door reaches here.

        Search, the picker, the full-rail popup and (through ``MainWindow``)
        Home's own two doors.  **The page does not decide which door it was**,
        which is §9.7's rule holding one level up: no page may special-case
        where a title click came from.

        A title the library does not hold opens nothing rather than an empty
        band — ``Library.item`` answers ``None`` and says why.
        """
        item = None if self._library is None else self._library.item(media_id)
        self.title_band.open_on(
            item, self.title_detail(media_id) if item is not None else None)
        self.results.set_scroll(0)

    def _layout_rails(self):
        """Stack the title band, then the rails, ``SP_XL`` apart.

        **The band is one more child at the top and nothing else.**  Ian's
        call, 2026-08-25: above the rails, pushing them down, rather than
        floating under the search bar — so it scrolls with the results, cannot
        cover a Filter or Hide flyout, and needs no dismissal of its own.
        Closed it is zero tall and hidden, so the ``SP_XL`` below it is skipped
        and a page that has never had a title committed looks exactly as it
        did.
        """
        y = 0
        rows = ([self.title_band] if self.title_band.is_open() else []) \
            + list(self._rail_rows)
        for r in rows:
            r.move(0, y)
            y += r.height() + theme.SP_XL
        self.results.content.setFixedHeight(max(0, y - theme.SP_XL))
        self.results.clamp()

    def result_count(self) -> int:
        """Distinct owned titles matching, **not** the number of tiles drawn.

        A rail shows ``RAIL_SAMPLE`` titles out of however many there are, and
        five genres out of twenty-odd, so those two numbers were never going to
        be the same one.  This is the one the label beside it names.
        """
        return self._result_count

    # ------------------------------------------------------------- the page
    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Everything on this page whose right or bottom edge is the frame's.
        # The results viewport runs to the bottom edge so the fifth rail clips
        # there (§9.11 — that clip is the scroll cue and must not be padded
        # away) and, since 2026-08-27, to the right edge as well; the search
        # bar and the header rule end on that same edge, and the Home button
        # holds the bottom-right corner.  They were not all on it before: the
        # rails stopped at CONTENT_W while the Home button was on the frame.
        self.results.setGeometry(
            theme.SP_PAGE, theme.EXPLORE_RAILS_Y,
            max(0, self.width() - 2 * theme.SP_PAGE),
            max(0, self.height() - theme.EXPLORE_RAILS_Y))
        self._search_x = self.width() - theme.SP_PAGE - theme.SEARCH_W
        self.search.move(self._search_x, self.search.y())
        if self.suggest_menu.isVisible():
            self.suggest_menu.move(self._search_x, self.suggest_menu.y())
        self._layout_rails()
        off = (theme.HOME_SCRIM - theme.SHAPE_ENTRY) // 2
        self.home_button.move(
            self.width() - theme.SP_PAGE - theme.SHAPE_ENTRY - off,
            self.height() - theme.SP_PAGE - theme.SHAPE_ENTRY - off)
        self.home_button.raise_()
        for m in self._menus:
            m.raise_()

    def mousePressEvent(self, event):
        # Click-away dismissal.  A flyout is a child of the page rather than a
        # popup window, so nothing grabs the mouse and this is where a click
        # outside every panel arrives.
        self.close_menus()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            if any(m.isVisible() for m in self._menus):
                self.close_menus()
            elif self.title_band.is_open():
                # **Before leaving, and after the menus.**  §9.10 wanted
                # Escape to mean "dismiss, or leave if there is nothing to
                # dismiss", and a title band is now something to dismiss.  A
                # rail's band is deliberately NOT in this list: §9.7 settled
                # that Escape does not close it, and the difference is real —
                # a rail band is closed by clicking its tile again and this
                # one has no tile to click.
                self.title_band.close_highlight()
            else:
                self.home_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
        # ``self.width()`` and not ``REF_W``: the rule terminates the header
        # band, and the band's right-hand end is the search bar, which is on
        # the frame.  Pinned to the artboard it stopped at 1400 with the rails
        # below it running to the window's own edge.
        p.drawLine(QPointF(theme.SP_PAGE, theme.EXPLORE_RULE_Y),
                   QPointF(self.width() - theme.SP_PAGE, theme.EXPLORE_RULE_Y))

        # A bare running total, naming no filter or hide state.  It sits on the
        # Filter label's x rather than the page margin: at x 40 it would land
        # directly under the source toggle's own label and read "MOVIES /
        # 60 MOVIES".  One consequence accepted knowingly — Adult being hidden
        # by default has no expression anywhere on the page until the Hide menu
        # is opened.  If that matters, the fix is an accent mark on the Hide
        # hexagon, not more words here.
        # "Series", not "Episodes": a TV rail holds one tile per show, and a
        # count that says episodes would be counting something not on screen.
        # Grouped, because the real library puts four digits here and "4116"
        # reads as an id rather than a quantity.
        label = "{:,} {}".format(
            self.result_count(),
            "Movies" if self.source_toggle.source() == "movies" else "Series")
        draw_text(p, QRectF(self._filter_x, theme.EXPLORE_COUNT_Y,
                            400, theme.T_MICRO.px + 4),
                  label, theme.T_MICRO, theme.TEXT_SECONDARY,
                  Qt.AlignLeft | Qt.AlignTop)
        p.end()
