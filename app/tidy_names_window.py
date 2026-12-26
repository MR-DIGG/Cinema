"""Window 9 — Tidy Names.  ``LAYOUT.md`` §23.

The films whose filename and whose matched title disagree, shown as a before
over an after with the changed characters marked, renamed only where ticked.

**Window 8's frame, doing the opposite half of one job.**  That one asks which
title a file is; this one asks whether a file already agreed to a title is
named for it.  Same 758 × 12-row shape, same header and footer, so learning one
is learning both — and the only structural difference is that this window's
left column lists *kinds of change* rather than decisions, because 683 renames
are five questions and not 683.

**The classes are sorted worst first, which is the inversion from Window 8.**
There the biggest group is the interesting one; here the biggest group is the
safe one — 624 punctuation rows a person ticks as a block — and the fourteen at
the top are where a wrong match is hiding.

**Nothing is renamed until Rename is pressed, and everything that is renamed is
written down first.**  `tidy_names.py` owns both of those; this window owns the
ticks, the preview and the count on the button.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QRectF, QThread, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import theme
from .local_data.match import filename as match_filename
from .tidy_names import (DUPLICATE, FILM_HELD, HELD, HIGHER_COPY,
                         LOWER_COPY, TidyNames, TidyTv)
from .unresolved_window import reveal
from .widgets import (FacetButton, HexButton, TextAction, diamond, draw_text,
                      paint_row)

#: One line each, saying what the class IS rather than restating its name.
#: A display table, so rewording a phrase never touches a row (§17.4).
KIND_NOTE = {
    DUPLICATE: "held back — red is a second copy, orange a 720p spare",
    HELD: "held back — two files cannot share one name",
    "a different title": "the name and the match disagree about what this is",
    "a word or two": "a word gained, lost or corrected",
    "accents and punctuation": "an accent restored, and punctuation with it",
    "accents": "an accent restored",
    "punctuation only": "punctuation only — mostly the colon",
    # television (§23b)
    "two files, one episode": "held back — two files claim one episode and nothing tells them apart",
    "two episodes in one file": "held back — the catalogue cannot say whether this is one episode or two",
    "a title would be lost": "held back — the new name would say less than the old one",
    "a different series name": "the name in front says another show",
    "a series gets its own folder": "out of a folder it shares — into Show · Year, season by season",
    "already in the film archive": "an identical copy is already there; this one goes",
    "a copy gets a variant tag": "a second copy of an episode, tagged with what set it apart",
    "the episode code would change": "the catalogue's episode list says another number; the row says why",
    "the season would change": "the library re-derived the season; the row says why",
    "films leave the series folder": "a film, moved to the film archive and named as one",
    "the series would be renamed": "one row per series folder — where a wrong match hides",
    "extras to Season 00": "moved into Show · Year - Season 00",
    "episodes into a season folder": "a season folder is created and the episodes move in",
    "a season folder would be merged": "into the season folder that already exists",
    "a season folder would be renamed": "Show · Year - Season nn, arc name kept",
    "an extra gains its season": "Season nn in front, so seven Deleted Scenes can share a folder",
    "the series prefix": "a release tag or an arc letter dropped from the front",
    "the episode title differs": "the library's title for this episode",
    "the episode title would be added": "the safe bulk — a title the name lacked",
}

#: The two halves of Window 9.  Not a second window: the same frame, the same
#: list, the same footer; only what is read and what a row can be differ.
MODE_FILMS, MODE_TV = "films", "tv"


def _gb(size) -> str:
    return "%.1f GB" % (size / 1073741824) if size else ""


class ChangeKindRow(FacetButton):
    """One kind of change: its name, and how many of it are ticked."""

    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.changes = []
        self._selected = False
        self.setFixedHeight(theme.SET_ROW_H)
        self.setAccessibleName(kind)

    @property
    def held(self) -> bool:
        return self.kind in FILM_HELD

    def set_selected(self, on: bool):
        if self._selected != on:
            self._selected = on
            self.update()

    def trailing(self) -> str:
        if self.held:
            return "%d held" % len(self.changes)
        return "%d / %d" % (sum(1 for c in self.changes if c.ticked),
                            len(self.changes))

    def paint_body(self, p: QPainter):
        """The held class is drawn in the destructive hue, and it earns it.

        §2 allows `DESTRUCTIVE_BASE` on a control that removes something; §21.7
        widened that to an error role.  This is the third reading and the
        narrowest: a class that **cannot be acted on at all**.  Nothing else in
        either data window is refused outright, so nothing else takes it.
        """
        box = QRectF(self.rect())
        if self._selected and not self.hot:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
            p.drawRect(box)
        paint_row(p, box, self.kind, self.hot, pad=theme.SP_M,
                  role=theme.T_TILE_TITLE,
                  ink=theme.DESTRUCTIVE_BASE if self.held else theme.TEXT_PRIMARY)
        draw_text(p, QRectF(box.left(), box.top(),
                            box.width() - theme.SP_M, box.height()),
                  self.trailing(), theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignRight | Qt.AlignVCenter)
        if self._selected:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
            p.drawRect(QRectF(box.left(), box.top(), theme.ROW_MARK_W,
                              box.height()))
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawRect(box.adjusted(1, 1, -1, -1))


class RenameRow(FacetButton):
    """One file: the name it has over the name it would get.

    **The changed runs are marked in the after line and the before line is left
    plain.**  A person comparing two seventy-character filenames will miss a
    comma; marking both would leave nothing to compare against.  The mark is
    `ACCENT_BASE`, which §2 spends on *the thing to act on* — here that is
    literally the characters the press would change.
    """

    double_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.change = None
        self.setFixedHeight(theme.SET_ROW_H)

    def set_change(self, change):
        self.change = change
        self.setVisible(change is not None)
        self.setAccessibleName(change.target_name if change else "")
        self.update()

    @staticmethod
    def _scope(change) -> str:
        return getattr(change, "scope", "file")

    def _facts(self, change) -> str:
        """The right-hand figure: a folder row counts its files, a file row
        says what tells two copies apart -- or, on television, why."""
        scope = self._scope(change)
        if scope in ("folder", "create"):
            n = getattr(change, "file_count", 0)
            return "%d file%s" % (n, "" if n == 1 else "s")
        reason = getattr(change, "reason", "")
        if reason:
            return reason
        return " · ".join(x for x in (change.resolution_class or "",
                                      _gb(change.size_bytes)) if x)

    @staticmethod
    def mark_ink(change) -> str:
        """The tick diamond's colour.  A held row's is the destructive hue —
        except on a 1080p/720p pair, where the higher copy, the one worth
        keeping, takes the caution hue and the lower the spare hue, so the
        pair reads keep-above-go and neither reads as an exact duplicate
        (§23.4b)."""
        role = getattr(change, "resolution_pair_role", "")
        if change.held:
            return {HIGHER_COPY: theme.CAUTION_BASE,
                    LOWER_COPY: theme.SPARE_BASE}.get(
                        role, theme.DESTRUCTIVE_BASE)
        return theme.ACCENT_BASE if change.ticked else ""

    @staticmethod
    def figure_ink(change) -> str:
        """The right-hand figure's colour.  ``1080p · 5.9 GB`` against
        ``720p · 0.9 GB`` is what a person compares, so on a pair it carries the
        same two hues as the diamonds; everywhere else it stays tertiary."""
        role = getattr(change, "resolution_pair_role", "")
        if role == HIGHER_COPY:
            return theme.CAUTION_BASE
        if role == LOWER_COPY:
            return theme.SPARE_BASE
        return theme.TEXT_TERTIARY

    def _before(self, change) -> str:
        scope = self._scope(change)
        if scope == "create":
            return "new folder"
        if scope == "folder":
            return "folder · " + change.current_name
        if getattr(change, "removes", False):
            return "%s  (goes; the copy stays)" % change.current_name
        if getattr(change, "moves", False):
            old = change.old_rel.rsplit("/", 1)[0] if "/" in change.old_rel else ""
            return "%s  (in %s)" % (change.current_name, old.split("/")[-1] or "the root")
        if getattr(change, "twin_rel_path", ""):
            return "%s  (also %s)" % (change.current_name, change.twin_rel_path)
        return change.current_name

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def paint_body(self, p: QPainter):
        change = self.change
        if change is None:
            return
        box = QRectF(self.rect())
        if self.hot:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL_HOVER)))
            p.drawRect(box)

        # The tick: MARK_SIZE, the flyouts' chosen-option diamond, so "this one
        # is chosen" has one spelling in the app.  A held row's is drawn in the
        # destructive hue and never fills.
        mark = theme.SET_MARK
        cy = box.center().y()
        p.setPen(Qt.NoPen)
        ink = self.mark_ink(change)
        if ink:
            p.setBrush(QBrush(QColor(ink)))
        else:
            p.setBrush(QBrush(QColor(*theme.LINE_CONTROL_RGBA)))
        p.drawPolygon(diamond(QRectF(box.left() + theme.SP_M, cy - mark / 2.0,
                                     mark, mark)))

        left = box.left() + theme.SP_M + mark + theme.SP_M
        figure_left = box.right() - theme.TIDY_FIG_W - theme.SP_M
        width = figure_left - left - theme.SP_M
        block = theme.T_TILE_META.px + theme.SP_HAIR + theme.T_TILE_TITLE.px
        top = box.top() + (box.height() - block) / 2.0

        draw_text(p, QRectF(left, top, width, theme.T_TILE_META.px),
                  self._before(change), theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        self._paint_after(p, left, top + theme.T_TILE_META.px + theme.SP_HAIR,
                          width, change)

        # A reason can be long; it takes the figure column and may overrun
        # it leftwards into the after-line's slack, elided.
        facts = self._facts(change)
        fig_w = theme.TIDY_FIG_W if not getattr(change, "reason", "") \
            else theme.TIDY_FIG_W * 2
        draw_text(p, QRectF(box.right() - fig_w - theme.SP_M, box.top(), fig_w,
                            box.height()),
                  facts, theme.T_TILE_META, self.figure_ink(change),
                  Qt.AlignRight | Qt.AlignVCenter, elide=True)
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawRect(box.adjusted(1, 1, -1, -1))

    def _paint_after(self, p: QPainter, x: float, y: float, width: float,
                     change) -> None:
        """The target name, run by run, so the changed characters can be lit.

        Drawn segment by segment rather than as one string because `draw_text`
        paints one colour — and the alternative, a rich-text document, brings a
        second text engine into a program that has exactly one (§5).
        """
        from .widgets import text_width

        cursor = x
        limit = x + width
        for text, changed in (change.segments or [(change.target_name, False)]):
            if cursor >= limit:
                break
            run = text_width(text, theme.T_TILE_TITLE)
            colour = theme.ACCENT_BASE if changed else theme.TEXT_PRIMARY
            draw_text(p, QRectF(cursor, y, min(run, limit - cursor),
                                theme.T_TILE_TITLE.px),
                      text, theme.T_TILE_TITLE, colour,
                      Qt.AlignLeft | Qt.AlignVCenter, elide=True)
            cursor += run


class TidyNamesWindow(QWidget):
    """Window 9.  A ``Qt.Window`` parented to Manage Data, built once."""

    #: Files were renamed, or a batch was put back.  Manage Data re-reads its
    #: figure; `MainWindow` re-reads the library, because a rename moves a path
    #: every still and every play resolves through.
    names_changed = Signal()

    def __init__(self, parent=None, data_dir=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle(f"{theme.APP_NAME} — Tidy Names")
        self.setFixedSize(theme.TIDY_W, theme.TIDY_H)
        self.setStyleSheet(f"background: {theme.SURFACE_PAGE};")
        self.setFocusPolicy(Qt.StrongFocus)

        self.tidy = TidyNames(data_dir)
        self.tv = TidyTv(self.tidy)
        self.mode = MODE_FILMS
        self.changes = []
        self.kinds = []
        self.kind_rows = []
        self._selected = 0
        self._scroll = 0
        self._class_scroll = 0
        self._note = ""
        self._worker = None

        self.rows = []
        for _ in range(theme.TIDY_ROWS):
            row = RenameRow(self)
            row.clicked.connect(lambda _=False, r=row: self._toggle(r))
            row.double_clicked.connect(lambda r=row: self._reveal(r))
            row.hide()
            self.rows.append(row)

        self.rename_button = HexButton("Rename", None, theme.TIDY_BTN_W,
                                       theme.SHAPE_ACTION, self)
        self.rename_button.clicked.connect(self.commit)
        self.all_action = TextAction("Tick all", self)
        self.all_action.clicked.connect(lambda: self._tick_kind(True))
        self.none_action = TextAction("None", self)
        self.none_action.clicked.connect(lambda: self._tick_kind(False))
        self.keep_action = TextAction("Leave alone", self)
        self.keep_action.clicked.connect(self.keep_unticked)
        self.undo_action = TextAction("Undo last batch", self)
        self.undo_action.clicked.connect(self.undo)
        # The mode switch, on the title line: two text actions, the current
        # one drawn as text rather than as an action.
        self.films_action = TextAction("Films", self)
        self.films_action.clicked.connect(lambda: self.set_mode(MODE_FILMS))
        self.tv_action = TextAction("TV", self)
        self.tv_action.clicked.connect(lambda: self.set_mode(MODE_TV))

        self.reload()

    # =============================================================== geometry
    def content_rect(self) -> QRectF:
        pad = theme.SET_PAD
        return QRectF(pad, pad, self.width() - 2 * pad, self.height() - 2 * pad)

    def body_top(self) -> float:
        return theme.SET_PAD + theme.SET_HEADER_H

    def list_top(self) -> float:
        return self.body_top() + theme.T_MICRO.px + theme.SP_SM

    def right_x(self) -> float:
        return theme.SET_PAD + theme.TIDY_CLASS_W + theme.SP_XL

    def footer_y(self) -> float:
        return self.height() - theme.SET_PAD - theme.SHAPE_ACTION

    def shown_kind_count(self) -> int:
        return min(len(self.kind_rows), theme.TIDY_CLASS_ROWS)

    def summary_y(self) -> float:
        """Under the class list -- which scrolls past TIDY_CLASS_ROWS."""
        return self.list_top() + self.shown_kind_count() * theme.SET_ROW_H \
            + theme.SP_L

    def _place_kind_rows(self):
        c = self.content_rect()
        limit = max(0, len(self.kind_rows) - theme.TIDY_CLASS_ROWS)
        self._class_scroll = max(0, min(limit, self._class_scroll))
        for i, row in enumerate(self.kind_rows):
            slot = i - self._class_scroll
            visible = 0 <= slot < theme.TIDY_CLASS_ROWS
            row.setVisible(visible)
            row.setFixedWidth(theme.TIDY_CLASS_W)
            if visible:
                row.move(round(c.left()), round(self.list_top()
                                                + slot * theme.SET_ROW_H))

    def resizeEvent(self, event):
        c = self.content_rect()
        self._place_kind_rows()
        y = theme.SET_PAD + (theme.SET_TITLE_H - self.tv_action.height()) / 2.0
        self.tv_action.move(round(c.right() - self.tv_action.width()), round(y))
        self.films_action.move(
            round(c.right() - self.tv_action.width() - theme.SP_L
                  - self.films_action.width()), round(y))
        for i, row in enumerate(self.rows):
            row.setFixedWidth(theme.TIDY_LIST_W)
            row.move(round(self.right_x()),
                     round(self.list_top() + i * theme.SET_ROW_H))
        y = self.footer_y()
        self.rename_button.move(round(c.left()), round(y))
        x = c.left() + theme.TIDY_BTN_W + theme.SP_XL
        for action in (self.all_action, self.none_action, self.keep_action):
            action.move(round(x), round(y + (theme.SHAPE_ACTION
                                             - action.height()) / 2.0))
            x += action.width() + theme.SP_L
        self.undo_action.move(
            round(c.right() - self.undo_action.width()),
            round(y + (theme.SHAPE_ACTION - self.undo_action.height()) / 2.0))
        super().resizeEvent(event)

    # ================================================================== state
    def set_mode(self, mode: str):
        if mode != self.mode and self._worker is None:
            self.mode = mode
            self._note = ""
            self.reload()

    def order(self):
        return (match_filename.TV_CHANGE_ORDER if self.mode == MODE_TV
                else match_filename.CHANGE_ORDER)

    def reload(self):
        self.changes = (self.tv.changes() if self.mode == MODE_TV
                        else self.tidy.changes())
        # The order is `filename.CHANGE_ORDER` (or its TV twin) with the empty
        # classes dropped — one list, so the window and the sorter cannot
        # disagree about which class is the alarming one.
        self.kinds = [k for k in self.order()
                      if any(c.change_kind == k for c in self.changes)]
        for row in self.kind_rows:
            row.setParent(None)
            row.deleteLater()
        self.kind_rows = []
        for kind in self.kinds:
            row = ChangeKindRow(kind, self)
            row.changes = [c for c in self.changes if c.change_kind == kind]
            row.clicked.connect(lambda _=False, r=row: self._select_kind(r))
            self.kind_rows.append(row)
        self._selected = 0
        self._scroll = 0
        self._class_scroll = 0
        # The current mode keeps the accent underline; the other goes quiet,
        # so the pair reads as "you are here / go there".
        self.films_action.set_tone(theme.ACCENT_BASE if self.mode == MODE_FILMS
                                   else theme.TEXT_TERTIARY)
        self.tv_action.set_tone(theme.ACCENT_BASE if self.mode == MODE_TV
                                else theme.TEXT_TERTIARY)
        self._sync()
        self.resizeEvent(None)

    def present(self):
        self.reload()
        self.show()
        self.raise_()
        self.activateWindow()

    def current_kind(self):
        if 0 <= self._selected < len(self.kind_rows):
            return self.kind_rows[self._selected]
        return None

    def shown(self) -> list:
        kind = self.current_kind()
        return kind.changes if kind else []

    def _select_kind(self, row):
        self._selected = self.kind_rows.index(row)
        self._scroll = 0
        self._sync()

    def current_batch(self):
        """The newest undoable press, of either mode: `TidyTv.batches` reads
        both tables, and a TV batch undone from the film side would put its
        files back and leave its folders renamed."""
        return self.tv.last_batch()

    def _sync(self):
        rows = self.shown()
        limit = max(0, len(rows) - theme.TIDY_ROWS)
        self._scroll = max(0, min(limit, self._scroll))
        for i, row in enumerate(self.rows):
            index = self._scroll + i
            row.set_change(rows[index] if index < len(rows) else None)
        for i, row in enumerate(self.kind_rows):
            row.set_selected(i == self._selected)
            row.update()
        kind = self.current_kind()
        held = bool(kind and kind.held)
        for action in (self.all_action, self.none_action, self.keep_action):
            action.setVisible(not held)
        ticked = self.ticked_count()
        busy = self._worker is not None
        verb = "Apply" if self.mode == MODE_TV else "Rename"
        self.rename_button.setEnabled(ticked > 0 and not busy)
        self.rename_button.set_accent(ticked > 0 and not busy)
        self.rename_button.set_label("%s %d" % (verb, ticked) if ticked
                                     else verb)
        batch = self.current_batch()
        self.undo_action.setVisible(batch is not None and not busy)
        if batch is not None:
            self.undo_action.set_label("Undo last batch · %d" % batch.file_count)
        self.update()

    def ticked_count(self) -> int:
        return sum(1 for c in self.changes if c.ticked and not c.held)

    # ================================================================ actions
    def _toggle(self, row):
        change = row.change
        if change is None or change.held:
            return
        change.ticked = not change.ticked
        self._sync()

    def _tick_kind(self, on: bool):
        kind = self.current_kind()
        if kind is None or kind.held:
            return
        for change in kind.changes:
            change.ticked = on
        self._sync()

    def _reveal(self, row):
        """Double click — show me this file on disk.  Window 8's gesture."""
        change = row.change
        if change is not None:
            reveal(change.path_on_disk())

    def keep_unticked(self):
        """Record every unticked row in this class as a name to leave alone.

        Without this the row a person deliberately refused — the filename with
        a note inside it — comes back every time the window opens, and a list
        that keeps re-asking a settled question is a list nobody finishes.
        """
        kind = self.current_kind()
        if kind is None or kind.held:
            return
        for change in kind.changes:
            if not change.ticked:
                self.tidy.keep(change)
        self.reload()

    def commit(self):
        if self._worker is not None:
            return
        if self.mode == MODE_FILMS:
            result = self.tidy.rename(self.changes, report=self._say)
            self._note = self._result_note(result)
            self.names_changed.emit()
            self.reload()
            return
        # Television moves files, and a film crossing to another drive is a
        # copy: minutes, not milliseconds.  Off the GUI thread, with the
        # count on the button standing in for a progress bar.
        changes = self.changes
        self._start_press(
            lambda progress: self.tv.apply(changes, report=None,
                                           progress=progress),
            self._on_applied)

    def _start_press(self, job, on_done):
        """One worker at a time, for either verb; `_sync` reads it."""
        self._worker = _PressWorker(job, self)
        self._worker.progressed.connect(self._on_progress)
        self._worker.finished_with.connect(on_done)
        self._note = "working…"
        self._sync()
        self._worker.start()

    def wait_for_press(self, timeout_ms: int = 600000) -> None:
        """Block until a running press finishes — `MainWindow.closeEvent`
        calls this on the way out.  A `QThread` destroyed while running
        aborts the process, and a press aborted mid-`shutil.move` leaves a
        truncated file under the house name that blocks that title's move
        for ever.  Ten minutes is longer than any copy this has been asked
        to do; a press still going after that is stuck on a drive, and the
        abort is the lesser harm."""
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(timeout_ms)

    def _on_progress(self, done: int, total: int):
        self._note = "%d of %d done" % (done, total)
        self.rename_button.set_label("%d / %d" % (done, total))
        self.update()

    def _on_applied(self, result: dict):
        self._worker = None
        self._note = (result["error"] if result.get("error")
                      else self._tv_result_note(result))
        self.names_changed.emit()
        self.reload()

    @staticmethod
    def _tv_result_note(result) -> str:
        if not any(result.get(k) for k in ("renamed", "moved", "folders", "created",
                                           "removed", "emptied", "skipped")):
            return "nothing was ticked"
        parts = []
        if result["renamed"]:
            parts.append("renamed %d" % result["renamed"])
        if result["moved"]:
            parts.append("moved %d" % result["moved"])
        if result.get("removed"):
            parts.append("removed %d copy(ies)" % result["removed"])
        if result["created"]:
            parts.append("created %d folder(s)" % result["created"])
        if result["folders"]:
            parts.append("renamed %d folder(s)" % result["folders"])
        if result.get("emptied"):
            parts.append("removed %d emptied folder(s)" % result["emptied"])
        note = " · ".join(parts) or "nothing done"
        if result["skipped"]:
            note += " · %d skipped: %s" % (result["skipped"], result["reasons"][0][1])
        return note

    def undo(self):
        if self._worker is not None:
            return
        batch = self.current_batch()
        if batch is None:
            return
        batch_id = batch.batch_id
        self._start_press(
            lambda progress: self.tv.undo_batch(batch_id, report=None),
            self._on_undone)

    def _on_undone(self, result: dict):
        self._worker = None
        if result.get("error"):
            self._note = result["error"]
        else:
            self._note = "put %d back%s" % (
                result["restored"],
                " · %d could not be" % result["skipped"]
                if result["skipped"] else "")
        self.names_changed.emit()
        self.reload()

    def _say(self, message: str):
        self._note = message

    @staticmethod
    def _result_note(result) -> str:
        """A no-work outcome is a sentence with a reason in it — §3's rule."""
        if not result["renamed"] and not result["skipped"]:
            return "nothing was ticked"
        note = "renamed %d file(s)" % result["renamed"]
        if result["skipped"]:
            note += " · %d skipped: %s" % (
                result["skipped"], result["reasons"][0][1])
        return note

    def wheelEvent(self, event):
        step = -1 if event.angleDelta().y() > 0 else 1
        if event.position().x() < self.right_x():
            self._class_scroll += step
            self._place_kind_rows()
            self.update()
            return
        limit = max(0, len(self.shown()) - theme.TIDY_ROWS)
        self._scroll = max(0, min(limit, self._scroll + step))
        self._sync()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    # ================================================================== paint
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        c = self.content_rect()
        line = QColor(*theme.LINE_CONTROL_RGBA)

        draw_text(p, QRectF(c.left(), theme.SET_PAD, c.width(),
                            theme.SET_TITLE_H),
                  "Tidy Names", theme.T_SECTION, theme.TEXT_PRIMARY)
        switch_w = (self.films_action.width() + theme.SP_L
                    + self.tv_action.width() + theme.SP_XL)
        draw_text(p, QRectF(c.left(), theme.SET_PAD, c.width() - switch_w,
                            theme.SET_TITLE_H),
                  self.header_note(), theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignRight | Qt.AlignVCenter)
        p.fillRect(QRectF(c.left(),
                          theme.SET_PAD + theme.SET_TITLE_H + theme.SP_SM,
                          c.width(), theme.RULE_W), line)

        draw_text(p, QRectF(c.left(), self.body_top(), theme.TIDY_CLASS_W,
                            theme.T_MICRO.px),
                  "What would change", theme.T_MICRO, theme.TEXT_SECONDARY)
        draw_text(p, QRectF(c.left(), self.body_top(), theme.TIDY_CLASS_W,
                            theme.T_MICRO.px),
                  "%d kinds" % len(self.kind_rows), theme.T_MICRO,
                  theme.TEXT_TERTIARY, Qt.AlignRight | Qt.AlignVCenter)
        for i in range(1, self.shown_kind_count()):
            p.fillRect(QRectF(c.left(), self.list_top() + i * theme.SET_ROW_H,
                              theme.TIDY_CLASS_W, theme.RULE_W), line)

        kind = self.current_kind()
        draw_text(p, QRectF(self.right_x(), self.body_top(),
                            theme.TIDY_LIST_W, theme.T_MICRO.px),
                  kind.kind if kind else "", theme.T_MICRO,
                  theme.TEXT_SECONDARY)
        draw_text(p, QRectF(self.right_x(), self.body_top(),
                            theme.TIDY_LIST_W, theme.T_MICRO.px),
                  KIND_NOTE.get(kind.kind, "") if kind else "", theme.T_MICRO,
                  theme.TEXT_TERTIARY, Qt.AlignRight | Qt.AlignVCenter)
        for i in range(1, min(len(self.shown()) - self._scroll,
                              theme.TIDY_ROWS)):
            p.fillRect(QRectF(self.right_x(),
                              self.list_top() + i * theme.SET_ROW_H,
                              theme.TIDY_LIST_W, theme.RULE_W), line)

        self._paint_summary(p, c)
        if not self.changes:
            draw_text(p, QRectF(self.right_x() + theme.SP_M, self.list_top(),
                                theme.TIDY_LIST_W, theme.SET_ROW_H),
                      self.empty_text(), theme.T_BODY, theme.TEXT_TERTIARY,
                      Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        p.end()

    def _paint_summary(self, p: QPainter, c: QRectF):
        y = self.summary_y()
        lines = ["%d of %d ticked" % (self.ticked_count(),
                                      len([x for x in self.changes
                                           if not x.held]))]
        held = [x for x in self.changes if x.held]
        if held:
            lines.append("%d held back, never renamed" % len(held))
        kept = self.tidy.kept_count()
        if kept:
            lines.append("%d left alone by hand" % kept)
        if self.mode == MODE_TV and self.tv.left_alone():
            lines.append("%d left alone — no episode number, or flat"
                         % self.tv.left_alone())
        if len(self.kind_rows) > theme.TIDY_CLASS_ROWS:
            lines.append("%d kinds — scroll the list" % len(self.kind_rows))
        if self._note:
            lines.append(self._note)
        for line in lines:
            draw_text(p, QRectF(c.left(), y, theme.TIDY_CLASS_W,
                                theme.PROGRESS_ROW_H),
                      line, theme.T_TILE_META, theme.TEXT_TERTIARY,
                      Qt.AlignLeft | Qt.AlignVCenter, elide=True)
            y += theme.PROGRESS_ROW_H + theme.SP_XS

    # ---------------------------------------------------------------- strings
    def header_note(self) -> str:
        if not self.tidy.available():
            return ""
        what = "film file" if self.mode == MODE_FILMS else "television file"
        if not self.changes:
            return "every %s is named for its title" % what
        # Held rows never change, so they are not counted as changing: a
        # library with only duplicates in it reads "0 would change · 24 held",
        # not "24 would change".
        held = sum(1 for c in self.changes if c.held)
        note = "%d would change" % (len(self.changes) - held)
        return note + (" · %d held" % held if held else "")

    def empty_text(self) -> str:
        if not self.tidy.available():
            return ("No library yet — run Match in Manage Data, and anything "
                    "whose name disagrees with its title will appear here.")
        what = "film file" if self.mode == MODE_FILMS else "television file"
        return "Nothing to tidy. Every %s is named for its title." % what


class _PressWorker(QThread):
    """One television press — Apply or Undo — off the GUI thread.  `TidyTv`'s
    two verbs are plain Python over sqlite and the filesystem, so they run
    here unchanged; the two signals are the only things that cross back.

    **`run` is wrapped, and the wrap is the fix of 2026-09-05.**  A press that
    raised — the `IntegrityError` a ghost row used to cause, or anything else
    — escaped the thread, `finished_with` never fired, `_worker` stayed set,
    and Rename, Undo and the mode switch were dead until the app was
    restarted.  Now the failure comes back as a result whose `error` names
    it, and the window recovers exactly as it does from a press that skipped
    a file.  Undo joined Apply here the same day: it undoes the cross-drive
    copies Apply was moved off the GUI thread for, and it ran on it.
    """

    progressed = Signal(int, int)
    finished_with = Signal(dict)

    def __init__(self, job, parent=None):
        super().__init__(parent)
        self._job = job

    def run(self):
        try:
            result = self._job(
                lambda done, total: self.progressed.emit(done, total))
        except Exception as exc:                        # pragma: no cover
            result = {"error": "%s: %s" % (type(exc).__name__, exc)}
        self.finished_with.emit(result)
