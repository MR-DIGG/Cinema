"""Window 4 — Manage Data.  ``LAYOUT.md`` §11.4.

Four things live here: the root folders that feed Scan, the catalogue fetch,
the three local stages, and the readout they all narrate into.

**Top to bottom is the dependency order** — roots → catalogue → scan → probe →
match → readout.  The window teaches the pipeline by being laid out as one,
which is worth more than putting the frequently-pressed buttons highest.

**The root folders are here and not in Settings.**  Scan is the list's only
reader, so it is an *input to* this window rather than a sibling of it, and a
window whose entire output is the input to the window beside it is two windows
describing one workflow (§11.5).

**One gate, both jobs.**  ``LocalDataJob`` and ``OnlineDataJob`` are separate
classes and separate child processes, but only one may run at a time app-wide:
Match holds ``online_data.db`` open, and on Windows ``os.replace`` over an open
file fails, so a catalogue publish landing mid-Match breaks the download.  A
gate whose halves lived in different windows is one somebody eventually routes
around — which is the strongest practical argument for the fetch living here.

**The accent travels.**  Whichever step is next-available wears the solid
hexagon; everything gated drops to ``LINE_TRACK`` and ``TEXT_TERTIARY``.  That
is what makes the window readable without reading it.

**Progress goes under the control that is running**, not into a status strip of
its own: the caption line beneath `Fetch Catalogue` and beneath the stage row is
`PROGRESS_ROW_H` tall whether it holds its resting sentence or a running job's
step, hairline and count, so a job starting shifts nothing.  The hairline is
`widgets.paint_progress` — §4's answer to progress, shared with the resume
block, and not a bar, because a bar is a rectangle and the tile thumbnail
spends the one the design allows.

**The readout is text on the page under a rule, not a boxed console.**  §4
spends the design's one legal rectangle on the tile thumbnail and §5 allows one
family, so there is no monospace well to put log lines in.  Timestamps hold
their column with tabular numerals instead, which costs nothing and is the only
alignment a readout actually needs.
"""

from __future__ import annotations

import os
import time
from collections import deque

from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QFileDialog,
                               QListView, QTreeView, QWidget)

from . import theme
from . import backup as backup_module
from .match_decisions import MatchDecisions
from .preferences import Preferences
from .tidy_names import TidyNames, TidyTv
from .tidy_names_window import TidyNamesWindow
from .exclude_window import ExcludeWindow
from .unresolved_window import UnresolvedWindow
from .widgets import (FacetButton, HexButton, SettingsRow, TextAction,
                      draw_text, font_for, paint_progress, text_width)
from .local_data import config as local_config
from .local_data import paths as local_paths
from .local_data import protocol as local_protocol
from .local_data import scan as local_scan
from .local_data.job import LocalDataJob
from .online_data.job import OnlineDataJob


# ================================================================= a root row

class RootRow(FacetButton):
    """One configured root folder.

    The label is a filesystem path, so it is ``T_BODY`` and not ``T_BUTTON``:
    §5's button role uppercases at paint time, and an uppercased path is a
    different path.  Paths are data, not labels.
    """

    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.root = root
        self._selected = False
        self.setFixedHeight(theme.MANAGE_ROOT_ROW_H)
        self.setAccessibleName(root.root_path)

    def selected(self) -> bool:
        return self._selected

    def set_selected(self, on: bool):
        if self._selected != on:
            self._selected = on
            self.update()

    def excluded_note(self) -> str:
        """How many folders under this root Scan leaves alone (§11.5).  Shown
        on the root's own row because that is where a person looks to see
        what Scan covers, and a root that reads whole while a quarter of it
        is shut out is the band lying by omission."""
        n = len(self.root.excluded_subfolders)
        if not n:
            return ""
        return "%d excluded" % n

    def paint_body(self, p: QPainter):
        """Hover and selection are **two states and two looks** — 2026-08-25.

        They used to share one boolean (``self.hot or self._selected``) and
        therefore one fill, so with two roots configured, selecting the first
        and then moving the pointer over the second drew both the same — and
        ``Remove`` dropped the one that was not under the cursor.  §11.5 says
        Remove "drops the *selected* root"; nothing on screen said which that
        was, and this is the one control in the app whose mistake costs a
        re-probe of a whole drive.

        The device is not invented here: it is the Log ledger's lit row
        (``LedgerView._paint_row``) — ``SURFACE_CONTROL`` and a 2 px
        ``ACCENT_BASE`` bar at the leading edge — so "this is the row that is
        selected" has one spelling in the app.  Hover keeps
        ``SURFACE_CONTROL_HOVER`` through ``paint_row``.  Both at once stay
        legible, because the bar is drawn over whichever fill went down.
        """
        box = QRectF(self.rect())
        if self._selected and not self.hot:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
            p.drawRect(box)
        if self.hot:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL_HOVER)))
            p.drawRect(box)
        # ``paint_row``'s ground and label, drawn here rather than through it
        # since 2026-09-24: the path has to elide BEFORE the trailing note,
        # and ``paint_row`` gives its label the whole row.
        note = self.excluded_note()
        tail = text_width(note, theme.T_MICRO) + theme.SP_L if note else 0
        draw_text(p, QRectF(theme.SP_M, box.top(),
                            max(0.0, box.width() - 2 * theme.SP_M - tail),
                            box.height()),
                  self.root.root_path, theme.T_BODY,
                  theme.TEXT_PRIMARY if self.hot else theme.TEXT_SECONDARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        if note:
            draw_text(p, QRectF(box.right() - tail - theme.SP_M, box.top(),
                                tail, box.height()),
                      note, theme.T_MICRO, theme.TEXT_TERTIARY,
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


# ================================================================= the readout

class Readout(QWidget):
    """Appended lines, capped and scrollable, never cleared between runs.

    Three decisions, one reason each.  It *scrolls* because §11.4.7 gives it
    eleven lines and a Scan produces thousands.  It *caps* at ``READOUT_CAP``
    because a scan of a large library would otherwise grow this list without
    bound for as long as the window is open.  It is *never cleared* because the
    line that matters is almost always the last one before something failed,
    and clearing on the next press destroys exactly that — so runs are
    separated by a rule and a stamped header instead.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lines = deque(maxlen=theme.READOUT_CAP)
        self._scroll = 0            # lines scrolled up from the bottom
        self._stamp_w = 0.0

    # ------------------------------------------------------------- content
    def append(self, text: str, strong: bool = False):
        stamp = time.strftime("%H:%M:%S")
        for part in str(text).splitlines() or [""]:
            self.lines.append((stamp, part, strong))
        self._scroll = 0            # a new line pins the view to the bottom
        self.update()

    def separate(self, title: str):
        """Mark the start of a run without discarding what came before."""
        self.lines.append((None, title, True))
        self._scroll = 0
        self.update()

    def line_h(self) -> float:
        return theme.T_TILE_META.px * theme.T_BODY.leading

    def visible_lines(self) -> int:
        return max(1, int(self.height() // self.line_h()))

    def max_scroll(self) -> int:
        return max(0, len(self.lines) - self.visible_lines())

    def wheelEvent(self, event):
        step = 1 if event.angleDelta().y() < 0 else -1
        self._scroll = max(0, min(self.max_scroll(), self._scroll + step * 3))
        self.update()
        event.accept()

    # --------------------------------------------------------------- paint
    def paintEvent(self, event):
        if not self.lines:
            return
        p = QPainter(self)
        n = self.visible_lines()
        end = len(self.lines) - self._scroll
        window = list(self.lines)[max(0, end - n):end]

        # The stamp column is measured once from a real stamp rather than
        # guessed, and the font is tabular so it cannot shimmy line to line.
        f = font_for(theme.T_TILE_META)
        f.setStyleHint(QFont.SansSerif)
        lh = self.line_h()
        y = 0.0
        for stamp, text, strong in window:
            if stamp is None:
                # A run separator: the rule carries it, not a blank line.
                p.fillRect(QRectF(0, y + lh / 2.0, self.width(), theme.RULE_W),
                           QColor(*theme.LINE_TRACK_RGBA))
            else:
                draw_text(p, QRectF(0, y, 66, lh), stamp, theme.T_TILE_META,
                          theme.TEXT_TERTIARY)
            colour = theme.TEXT_PRIMARY if strong else theme.TEXT_SECONDARY
            draw_text(p, QRectF(70, y, max(0, self.width() - 70), lh),
                      text, theme.T_TILE_META, colour, elide=True)
            y += lh
        p.end()


# ================================================================== the window

class ManageDataWindow(QWidget):
    """Window 4.  Parented to ``MainWindow``, never to ``SettingsWindow``.

    §11.4.4: if this were a child of the settings window, closing Settings
    would destroy it **mid-scan**.  The settings window may be closed, reopened
    and closed again while a stage runs, and the run survives all of it.
    """

    STAGES = local_protocol.STAGES

    library_changed = Signal()

    def __init__(self, parent=None, data_dir=None, preferences=None,
                 backup_note: str = ""):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle(f"{theme.APP_NAME} — Manage Data")
        self.resize(theme.MANAGE_W, theme.MANAGE_H)
        self.setMinimumSize(theme.MANAGE_MIN_W, theme.MANAGE_MIN_H)
        self.setStyleSheet(f"background: {theme.SURFACE_PAGE};")
        self.setFocusPolicy(Qt.StrongFocus)

        # ``Layout`` is the worker's own ``--data-dir`` seam, reused here so
        # the window can be pointed at a sandbox exactly the way the child can.
        # Without it the smoke test would read the user's real root folders and
        # its gating checks would pass or fail depending on whose machine it
        # ran on.
        self.layout = local_paths.Layout(data_dir)
        self._data_dir = str(self.layout.root) if data_dir else None
        self._cfg_path = self.layout.config
        self.cfg = local_config.load(self._cfg_path)
        self.root_rows = []
        self._root_scroll = 0
        self._gate_note = ""
        # What the caption line under the running control shows.  ``_running``
        # is "fetch" or a stage name, so the progress appears under the control
        # that is actually working rather than in a fixed status strip.
        self._running = None
        self._step_label = ""
        self._progress = None            # (done, total); total <= 0 == unknown

        # --- roots -------------------------------------------------------
        self.add_action = TextAction("Add", self)
        self.remove_action = TextAction("Remove", self)
        self.edit_action = TextAction("Edit", self)
        self.exclude_action = TextAction("Exclude", self)
        self.add_action.clicked.connect(self.add_root)
        self.remove_action.clicked.connect(self.remove_selected_root)
        self.edit_action.clicked.connect(self.edit_selected_root)
        self.exclude_action.clicked.connect(self.open_exclude)
        # Window 11, built once and re-presented (§11.5).
        self.exclude_window = None

        # --- the four buttons -------------------------------------------
        self.fetch_button = HexButton("Fetch Catalogue", None,
                                      theme.FETCH_BTN_W, theme.SHAPE_ACTION, self)
        self.stage_buttons = {}
        for stage in self.STAGES:
            b = HexButton(stage.capitalize(), None, theme.STAGE_BTN_W,
                          theme.SHAPE_ACTION, self)
            b.clicked.connect(lambda _=False, s=stage: self.run_stage(s))
            self.stage_buttons[stage] = b
        self.fetch_button.clicked.connect(self.run_fetch)

        self.cancel_action = TextAction("Cancel", self)
        self.cancel_action.clicked.connect(self.cancel_running)
        self.cancel_action.hide()

        # Probe schedules itself off ``probe_signature``, so pressing it on an
        # unchanged library correctly does nothing — and a button that
        # correctly does nothing is indistinguishable from a broken one.  The
        # child has always had ``--force``; this is the only way to reach it
        # without a terminal.  It shares the Cancel slot because the two are
        # mutually exclusive by construction: one is the idle affordance and
        # the other the busy one, so the row needs no extra geometry.
        self.reprobe_action = TextAction("Re-probe all", self)
        self.reprobe_action.clicked.connect(
            lambda: self.run_stage(local_protocol.STAGE_PROBE, force=True))

        # --- the fifth band ----------------------------------------------
        # After Match and before the readout, because it reads Match's output:
        # top to bottom in this window is the dependency order, and a control
        # that acts on what the stage above it produced belongs under it.
        self.decisions = MatchDecisions(data_dir)
        self.unresolved_row = SettingsRow("Unresolved files",
                                          SettingsRow.WINDOW, self)
        self.unresolved_row.clicked.connect(self.open_unresolved)
        self.unresolved_window = None
        #: None until the first read: "no library yet" and "nothing parked"
        #: are different sentences and an empty list cannot tell them apart.
        self._unresolved_items = None
        #: Decisions the library has not carried out — `MatchDecisions.owed`,
        #: cached beside the list because both come from the same refresh and
        #: the note is repainted far more often than either is re-read.
        self._decisions_owed = 0

        # --- the sixth band ----------------------------------------------
        # The other half of Match's aftermath: what it placed, under a name
        # that disagrees with the title it placed it at.  Under Unresolved
        # because it depends on a file having been placed at all.
        self.tidy = TidyNames(data_dir)
        self.tidy_tv = TidyTv(self.tidy)
        self.tidy_row = SettingsRow("Tidy Names", SettingsRow.WINDOW, self)
        self.tidy_row.clicked.connect(self.open_tidy_names)
        self.tidy_window = None
        self._tidy_changes = None
        self._tidy_tv_changes = None

        # --- the seventh band: the backup (§11.8) ----------------------------
        # Under Tidy Names and above the readout: the last thing in the
        # dependency order, because it copies what everything above it
        # produced that cannot be produced again.  The row backs up; the
        # action beside it chooses where.  ``preferences`` is app-wide and
        # handed in by ``MainWindow``; a window built without one gets an
        # unloaded store, so the row still behaves and writes nowhere real.
        self.preferences = (preferences if preferences is not None
                            else Preferences())
        self.backup_row = SettingsRow("Back up my data", SettingsRow.TERMINAL,
                                      self)
        self.backup_row.clicked.connect(self.back_up_now)
        self.backup_folder_action = TextAction("Change folder", self)
        self.backup_folder_action.clicked.connect(self.choose_backup_folder)
        #: The sentence the row's trailing text prints: the boot's result
        #: first, then whatever the last press did.
        self._backup_note = str(backup_note or "")

        self.readout = Readout(self)

        # --- the two jobs behind one gate --------------------------------
        self.local_job = LocalDataJob(self)
        self.online_job = OnlineDataJob(self)
        for job in (self.local_job, self.online_job):
            job.message.connect(self.readout.append)
            job.busy_changed.connect(self._on_busy)
            job.finished.connect(self._on_finished)
            # Both children have always reported these; nothing listened until
            # the caption line learned to show them (§11.4.9).
            job.step_changed.connect(self._on_step)
            job.progress.connect(self._on_progress)
        self.local_job.unavailable.connect(
            lambda why: self.readout.append(why, strong=True))

        # An unreadable config draws an EMPTY root list, which is exactly what
        # a first run draws — so without this line the window's most alarming
        # state is also its most ordinary one, and the user's next move is to
        # add a folder, which is the move that used to overwrite the file.
        if self.cfg.damaged:
            self.readout.append(
                "%s Your root folders are still in that file — they are not "
                "shown here, and they cannot be changed until it is fixed or "
                "removed."
                % (self.cfg.damage_reason or "config.json could not be read."),
                strong=True)

        self._rebuild_roots()
        self.refresh_gates()

    # =============================================================== geometry
    # Named so the window and the smoke test cannot each do the addition and
    # get different answers.  §11.4.7's table, in order.
    def content_rect(self) -> QRectF:
        pad = theme.SET_PAD
        return QRectF(pad, pad, max(0.0, self.width() - 2 * pad),
                      max(0.0, self.height() - 2 * pad))

    def body_top(self) -> float:
        return theme.SET_PAD + theme.SET_HEADER_H

    def roots_top(self) -> float:
        return self.body_top() + theme.T_MICRO.px + theme.SP_SM

    def root_rows_cap(self) -> int:
        """The most rows the band will take before it scrolls.

        ``MANAGE_ROOT_ROWS_MAX`` at the design height, and **one more for
        every ``MANAGE_ROOT_ROW_H`` the window is taller than ``MANAGE_H``**
        (the 2026-09-24 rule, re-based on the thin row).  A person on a
        taller display who drags the window down is asking for more of
        *something*; the list is the thing that grows with the library, so
        the list is what the height buys, and the readout keeps its lines.
        """
        extra = max(0, (self.height() - theme.MANAGE_H)
                    // theme.MANAGE_ROOT_ROW_H)
        return theme.MANAGE_ROOT_ROWS_MAX + int(extra)

    def root_rows_visible(self) -> int:
        """How many root rows the band shows — **every root**, 2026-09-25.

        The band is as tall as the list, between ``MANAGE_ROOT_ROWS`` (the
        empty band's sentence needs a row) and ``root_rows_cap()``.  The
        2026-09-24 build showed three 44 px rows and scrolled the rest; Ian
        had six roots, so half the list was behind a wheel he had no reason
        to reach for.  The row went to 26 (``MANAGE_ROOT_ROW_H``) and the
        band grew to fit, and everything under it moves with it.
        """
        return max(theme.MANAGE_ROOT_ROWS,
                   min(len(self.root_rows), self.root_rows_cap()))

    def roots_bottom(self) -> float:
        return (self.roots_top()
                + self.root_rows_visible() * theme.MANAGE_ROOT_ROW_H)

    def roots_actions_y(self) -> float:
        return self.roots_bottom() + theme.SP_M

    def first_rule_y(self) -> float:
        return self.roots_actions_y() + theme.RAIL_HEAD_H + theme.SP_XL

    def fetch_y(self) -> float:
        return self.first_rule_y() + theme.RULE_W + theme.SP_XL

    def caption_y(self, band_y: float) -> float:
        """The line under a button band — a sentence, or a progress row.

        It is ``PROGRESS_ROW_H`` 14 tall either way, not ``T_TILE_META``'s 10.5:
        the taller of the two contents sizes the band, so a job starting cannot
        shift the rule and the readout down by three and a half pixels.
        """
        return band_y + theme.SHAPE_ACTION + theme.SP_S

    def stages_y(self) -> float:
        return (self.caption_y(self.fetch_y()) + theme.PROGRESS_ROW_H
                + theme.SP_XL)

    def unresolved_y(self) -> float:
        return (self.caption_y(self.stages_y()) + theme.PROGRESS_ROW_H
                + theme.SP_XL)

    def tidy_y(self) -> float:
        return self.unresolved_y() + theme.SET_ROW_H + theme.SP_XL

    def backup_y(self) -> float:
        return self.tidy_y() + theme.SET_ROW_H + theme.SP_XL

    def second_rule_y(self) -> float:
        return self.backup_y() + theme.SET_ROW_H + theme.SP_XL

    def readout_y(self) -> float:
        return self.second_rule_y() + theme.RULE_W + theme.SP_XL

    # =============================================================== layout
    def resizeEvent(self, event):
        c = self.content_rect()

        # A taller window shows more rows, so a scroll that was needed at
        # the old height may now point past the end.
        limit = max(0, len(self.root_rows) - self.root_rows_visible())
        self._root_scroll = max(0, min(limit, self._root_scroll))
        for i, row in enumerate(self.root_rows):
            row.setFixedWidth(round(c.width()))
            row.move(round(c.left()),
                     round(self.roots_top() + (i - self._root_scroll)
                           * theme.MANAGE_ROOT_ROW_H))
            visible = 0 <= (i - self._root_scroll) < self.root_rows_visible()
            row.setVisible(visible)

        x = c.left()
        for action in (self.add_action, self.remove_action, self.edit_action,
                       self.exclude_action):
            action.move(round(x), round(self.roots_actions_y()))
            x += action.width() + theme.SP_L

        self.fetch_button.move(round(c.left()), round(self.fetch_y()))

        x = c.left()
        for stage in self.STAGES:
            self.stage_buttons[stage].move(round(x), round(self.stages_y()))
            x += theme.STAGE_BTN_W + theme.SP_M
        for action in (self.cancel_action, self.reprobe_action):
            action.move(
                round(c.right() - action.width()),
                round(self.stages_y()
                      + (theme.SHAPE_ACTION - action.height()) / 2.0))

        self.unresolved_row.setFixedWidth(round(c.width()))
        self.unresolved_row.move(round(c.left()), round(self.unresolved_y()))
        self.tidy_row.setFixedWidth(round(c.width()))
        self.tidy_row.move(round(c.left()), round(self.tidy_y()))
        # The row gives up the action's width on its right, so the two never
        # overlap and the trailing text elides before the action, not under it.
        action_w = self.backup_folder_action.width()
        self.backup_row.setFixedWidth(
            max(1, round(c.width() - action_w - theme.SP_M)))
        self.backup_row.move(round(c.left()), round(self.backup_y()))
        self.backup_folder_action.move(
            round(c.right() - action_w),
            round(self.backup_y()
                  + (theme.SET_ROW_H - self.backup_folder_action.height()) / 2.0))

        self.readout.setGeometry(
            round(c.left()), round(self.readout_y()), round(c.width()),
            max(0, round(c.bottom() - self.readout_y())))
        super().resizeEvent(event)

    # ================================================================ paint
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        c = self.content_rect()
        line = QColor(*theme.LINE_CONTROL_RGBA)

        draw_text(p, QRectF(c.left(), theme.SET_PAD, c.width(), theme.SET_TITLE_H),
                  "Manage Data", theme.T_SECTION, theme.TEXT_PRIMARY)
        p.fillRect(QRectF(c.left(), theme.SET_PAD + theme.SET_TITLE_H + theme.SP_SM,
                          c.width(), theme.RULE_W), line)

        draw_text(p, QRectF(c.left(), self.body_top(), c.width(), theme.T_MICRO.px),
                  "Root folders", theme.T_MICRO, theme.TEXT_SECONDARY)

        # Hairlines BETWEEN visible root rows only.
        shown = min(len(self.root_rows) - self._root_scroll,
                    self.root_rows_visible())
        for i in range(1, max(0, shown)):
            p.fillRect(QRectF(c.left(),
                              self.roots_top() + i * theme.MANAGE_ROOT_ROW_H,
                              c.width(), theme.RULE_W), line)
        # A list longer than the band says so at the label's trailing edge —
        # "1 more below" — because a row that is off the end is otherwise
        # indistinguishable from a root that was never added.
        more = self.roots_overflow_note()
        if more:
            draw_text(p, QRectF(c.left(), self.body_top(), c.width(),
                                theme.T_MICRO.px),
                      more, theme.T_MICRO, theme.TEXT_TERTIARY,
                      Qt.AlignRight | Qt.AlignVCenter)
        if not self.root_rows:
            draw_text(p, QRectF(c.left() + theme.SP_M, self.roots_top(),
                                c.width(), theme.MANAGE_ROOT_ROW_H),
                      "No root folders yet — Add one before scanning.",
                      theme.T_BODY, theme.TEXT_TERTIARY)

        p.fillRect(QRectF(c.left(), self.first_rule_y(), c.width(), theme.RULE_W),
                   line)
        self._paint_caption(p, c, self.fetch_y(), "fetch", self.catalogue_note())
        self._paint_caption(p, c, self.stages_y(), "stage", self._gate_note)

        p.fillRect(QRectF(c.left(), self.second_rule_y(), c.width(), theme.RULE_W),
                   line)
        p.end()

    # -------------------------------------------------------------- captions
    #: How the progress row splits: a label column, the hairline, a count.
    CAP_LABEL_W = 240
    CAP_COUNT_W = 140

    def _paint_caption(self, p: QPainter, c: QRectF, band_y: float,
                       which: str, resting: str):
        """The line under one button band.

        It shows the progress of whatever is running *under the control that is
        running it*, and its resting sentence otherwise.  A fixed status strip
        somewhere else in the window would have been less code and would make
        the reader look in two places to answer one question.
        """
        y = self.caption_y(band_y)
        mine = (self._running == "fetch" if which == "fetch"
                else self._running in self.STAGES)
        if not mine:
            draw_text(p, QRectF(c.left(), y, c.width(), theme.PROGRESS_ROW_H),
                      resting, theme.T_TILE_META, theme.TEXT_TERTIARY,
                      Qt.AlignLeft | Qt.AlignVCenter, elide=True)
            return

        label = self._step_label or "Working…"
        draw_text(p, QRectF(c.left(), y, self.CAP_LABEL_W, theme.PROGRESS_ROW_H),
                  label, theme.T_TILE_META, theme.TEXT_SECONDARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)

        bar_x = c.left() + self.CAP_LABEL_W + theme.SP_M
        bar_w = (c.width() - self.CAP_LABEL_W - theme.SP_M
                 - self.CAP_COUNT_W - theme.SP_M)
        done, total = self._progress or (0, 0)
        if bar_w > theme.PROGRESS_MARKER:
            # No total means no marker: the child has not counted the work yet,
            # and a marker without a denominator would be a guess drawn as a
            # fact.  The track alone still says "something is happening here".
            paint_progress(p, bar_x, y, bar_w,
                           (done / total) if total > 0 else 0.0,
                           marker=total > 0)

        if self._progress is None:
            count = ""
        elif total > 0:
            count = f"{done:,} / {total:,}"
        else:
            count = f"{done:,}"
        draw_text(p, QRectF(c.right() - self.CAP_COUNT_W, y,
                            self.CAP_COUNT_W, theme.PROGRESS_ROW_H),
                  count, theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignRight | Qt.AlignVCenter)

    def _on_step(self, key: str, phase: str, label: str):
        if phase == local_protocol.START:
            self._step_label = label
            # A new step restarts the count; carrying the old one forward would
            # briefly show the previous step's total against this one's work.
            self._progress = None
            self.update()

    def _on_progress(self, key: str, done: int, total: int):
        self._progress = (done, total)
        self.update()

    # ================================================================ state
    def catalogue_db(self):
        return self.layout.online_db

    def catalogue_note(self) -> str:
        db = self.catalogue_db()
        if not db.exists():
            return "No catalogue on disk"
        st = db.stat()
        return "Catalogue · %.1f GB · built %s" % (
            st.st_size / 2**30, time.strftime("%d %b", time.localtime(st.st_mtime)))

    def _stage_available(self, stage: str):
        """(enabled, why-not) for one stage, from the same facts the child checks.

        The child is still the authority — every precondition exits 3 with a
        sentence, and that sentence is what the readout shows.  This only greys
        a button where the answer is already known, which is §11.4.1's rule:
        do not guess, but do not offer a press that cannot work either.
        """
        if not self.cfg.roots:
            return False, "Add a root folder before scanning."
        if stage == local_protocol.STAGE_SCAN:
            return True, ""
        if not self.layout.local_db.exists():
            return False, "Probe and Match need a completed scan."
        if stage == local_protocol.STAGE_PROBE:
            return True, ""
        if not self.catalogue_db().exists():
            return False, "Match needs the catalogue — fetch it first."
        return True, ""

    def next_step(self) -> str:
        """Which control wears the accent: the first thing that can be done."""
        if not self.cfg.roots:
            return ""
        if not self.catalogue_db().exists():
            return "fetch"
        for stage in self.STAGES:
            ok, _ = self._stage_available(stage)
            if ok:
                return stage
        return ""

    def refresh_gates(self):
        busy = self.local_job.busy or self.online_job.busy
        nxt = "" if busy else self.next_step()

        self.fetch_button.setEnabled(not busy)
        self.fetch_button.set_accent(nxt == "fetch")

        note = ""
        for stage in self.STAGES:
            ok, why = self._stage_available(stage)
            self.stage_buttons[stage].setEnabled(ok and not busy)
            self.stage_buttons[stage].set_accent(stage == nxt)
            if not ok and not note:
                note = why

        if busy:
            running = (self.local_job.stage.capitalize()
                       if self.local_job.busy else "Fetch Catalogue")
            note = f"{running} is running — one data job at a time."
        self._gate_note = note

        for action in (self.add_action, self.remove_action, self.edit_action,
                       self.exclude_action):
            action.setEnabled(not busy)
        self.cancel_action.setVisible(busy)
        # Offered only where the plain press can already work: Re-probe is the
        # same stage with the same preconditions, so it must never be the one
        # control in the row that looks available when Probe is greyed.
        probe_ok, _ = self._stage_available(local_protocol.STAGE_PROBE)
        self.reprobe_action.setVisible(probe_ok and not busy)

        # The fifth band is unavailable while a job runs, and it says why.
        # Not politeness: Match ends in ``store.publish``, an ``os.replace``
        # over ``matched_data.db``, so a decision written during a run lands in
        # the file that is about to be thrown away — a press that appears to
        # work and silently does not, which is the exact failure this window
        # was built to end.
        self.unresolved_row.setEnabled(not busy)
        self.tidy_row.setEnabled(not busy)
        self.refresh_unresolved()
        self.refresh_tidy()
        self.refresh_backup()
        self.update()

    # -------------------------------------------------------- the fifth band
    def unresolved_note(self) -> str:
        """What the band's right-hand figure says, in one short phrase.

        Four states and four sentences, because they are four different
        things: a job is running, Match has not run, Match placed everything,
        or there is work — and a bare "0" would read the same for the middle
        two.
        """
        if not self.unresolved_row.isEnabled():
            return "while a job runs"
        items = self._unresolved_items
        if items is None:
            return ""
        # **`owed`, never `pending`.**  `pending` counts every decision on
        # record, so this line used to say "106 waiting for Match" for ever —
        # the count included the ninety-eight the last Match had already
        # carried out, and it could not go down.  `owed` asks the library
        # whether each decision has actually happened.
        waiting = self._decisions_owed or 0
        if not items:
            # A decision not yet carried out is the only thing worth saying
            # once the list is empty: it is the state where the library on
            # screen still disagrees with what the person believes they fixed.
            return (f"{waiting} waiting for Match" if waiting
                    else "nothing parked")
        undecided = sum(1 for i in items if not i.decision)
        files = sum(i.parked_count for i in items if not i.decision)
        note = f"{undecided} to decide · {files} files"
        return note + (f" · {waiting} waiting for Match" if waiting else "")

    def refresh_unresolved(self):
        there = self.decisions.matched_db().exists()
        self._unresolved_items = self.decisions.items() if there else None
        self._decisions_owed = self.decisions.owed() if there else 0
        self.unresolved_row.set_trailing(self.unresolved_note())

    # --------------------------------------------------------- the sixth band
    def tidy_note(self) -> str:
        """Four states again, and the same reason as §11.4.11's four.

        A bare `0` cannot tell "Match has never run" from "every film file is
        already named for its title", and those are opposite.
        """
        if not self.tidy_row.isEnabled():
            return "while a job runs"
        changes = self._tidy_changes
        if changes is None:
            return ""
        tv = self._tidy_tv_changes or []
        if not changes and not tv:
            return "every file is named for its title"
        # Two figures, because the window has two sides (§23b) and a person
        # deciding whether to open it wants to know which side has work.
        parts = []
        if changes:
            held = sum(1 for c in changes if c.held)
            parts.append("%d film%s" % (len(changes) - held,
                                        "" if len(changes) - held == 1 else "s"))
        if tv:
            held = sum(1 for c in tv if c.held)
            parts.append("%d television" % (len(tv) - held))
        return " · ".join(parts) or "held only"

    def refresh_tidy(self):
        there = self.tidy.matched_db().exists()
        self._tidy_changes = self.tidy.changes() if there else None
        self._tidy_tv_changes = self.tidy_tv.changes() if there else None
        self.tidy_row.set_trailing(self.tidy_note())

    def open_tidy_names(self):
        """Window 9, built once and re-presented — Window 8's own lifecycle."""
        if self.tidy_window is None:
            self.tidy_window = TidyNamesWindow(self, self._data_dir)
            self.tidy_window.names_changed.connect(self._on_names_changed)
        self.tidy_window.present()

    def _on_names_changed(self):
        """A rename moved a path the library resolves stills and playback
        through, so this one goes further than a decision does: the figure is
        re-read AND `library_changed` is emitted, because every page holding a
        file path is now holding a stale one."""
        self.refresh_tidy()
        self.library_changed.emit()

    def open_unresolved(self):
        """Window 8, built once and re-presented — Window 4's own lifecycle."""
        if self.unresolved_window is None:
            self.unresolved_window = UnresolvedWindow(self, self._data_dir)
            self.unresolved_window.decisions_changed.connect(
                self.refresh_unresolved)
        self.unresolved_window.present()

    def _on_busy(self, busy: bool):
        self.refresh_gates()

    def _begin(self, which: str):
        self._running = which
        self._step_label = ""
        self._progress = None
        self.update()

    def _end(self):
        self._running = None
        self._step_label = ""
        self._progress = None
        self.update()

    def _on_finished(self, ok: bool, summary: str):
        self._end()
        self.refresh_gates()
        if ok:
            # Scan and Probe rewrite dataset B; Match rewrites the mapping.
            # Either way ownership and 4K status on every visible tile can
            # change underneath Explore — but this window must not know Explore
            # exists, so it says so and stops (§11.4.5).
            self.library_changed.emit()

    # ================================================================ actions
    def run_stage(self, stage: str, force: bool = False):
        if self.local_job.busy or self.online_job.busy:
            return
        self._begin(stage)
        # The heading says which of the two presses this was, because the
        # readout is the only record afterwards and "Probe" reading the same
        # for both would make a forced run indistinguishable from a normal one
        # that happened to find work.
        self.readout.separate(
            f"{stage.capitalize()} — every file" if force else stage.capitalize())
        if not self.local_job.start(stage, data_dir=self._data_dir, force=force):
            self._end()

    def run_fetch(self):
        if self.local_job.busy or self.online_job.busy:
            return
        self._begin("fetch")
        self.readout.separate("Fetch Catalogue")
        if not self.online_job.start(data_dir=self._data_dir):
            self._end()

    def cancel_running(self):
        if self.local_job.busy:
            self.local_job.cancel()
        elif self.online_job.busy:
            self.online_job.cancel()

    # ------------------------------------------------------------ the roots
    def _rebuild_roots(self):
        for row in self.root_rows:
            row.setParent(None)
            row.deleteLater()
        self.root_rows = []
        for root in self.cfg.roots:
            row = RootRow(root, self)
            row.clicked.connect(lambda _=False, r=row: self.select_root(r))
            row.show()
            self.root_rows.append(row)
        self._root_scroll = 0
        self.resizeEvent(None) if self.width() else None
        self.update()

    def selected_root(self):
        for row in self.root_rows:
            if row.selected():
                return row.root
        return None

    def select_root(self, row):
        for other in self.root_rows:
            other.set_selected(other is row)

    def roots_overflow_note(self) -> str:
        above = self._root_scroll
        below = max(0, len(self.root_rows) - self._root_scroll
                    - self.root_rows_visible())
        parts = []
        if above:
            parts.append("%d above" % above)
        if below:
            parts.append("%d below" % below)
        return " · ".join(parts)

    def scroll_roots(self, step: int):
        """Move the root list by ``step`` rows, clamped; rows re-place."""
        limit = max(0, len(self.root_rows) - self.root_rows_visible())
        new = max(0, min(limit, self._root_scroll + step))
        if new != self._root_scroll:
            self._root_scroll = new
            self.resizeEvent(None)
            self.update()

    def wheelEvent(self, event):
        """The wheel scrolls the root list when it is over the band — the
        list had ``_root_scroll`` from the first build and nothing ever moved
        it, so a fourth root was hidden and unreachable (2026-09-24).  The
        readout has its own ``wheelEvent`` and takes the wheel over itself."""
        y = event.position().y()
        if self.roots_top() <= y < self.roots_bottom() and self.root_rows:
            self.scroll_roots(1 if event.angleDelta().y() < 0 else -1)
            event.accept()
            return
        super().wheelEvent(event)

    def _config_writable(self) -> bool:
        """The one gate in front of every root edit.

        Checked **before** the mutation and not after, because ``self.cfg`` is
        the object the root list is drawn from: mutating it and then failing to
        save would leave the window showing a list the file does not hold,
        which is §2's rule and the same divergence the account-name field had.

        An empty root list and an unreadable one look identical on screen —
        that is precisely what made the old behaviour dangerous — so the
        sentence has to name the cause rather than the symptom.
        """
        if not self.cfg.damaged:
            return True
        self.readout.append(
            "%s Root folders cannot be changed until it is fixed or removed — "
            "that file is the only record of which folders you chose."
            % (self.cfg.damage_reason or "config.json could not be read."),
            strong=True)
        return False

    def _save(self) -> bool:
        """Persist the root list, and say so when it does not persist.

        Returns False rather than raising: every caller is a Qt slot, where an
        exception is printed to stderr and swallowed — so a raise here reads
        on screen as the button doing nothing at all.
        """
        try:
            local_config.save(self.cfg, self._cfg_path)
            return True
        except local_config.ConfigError as exc:
            self.readout.append(str(exc), strong=True)
            return False
        except OSError as exc:
            self.readout.append(
                "The root folder list could not be saved (%s)." % exc,
                strong=True)
            return False

    def folder_dialog(self, title: str, start: str = "") -> QFileDialog:
        """The folder browser Add uses — Qt's own, set to take several.

        **Not the native dialog, because the native one takes one folder.**
        ``getExistingDirectory`` hands the platform picker a single-selection
        contract on every OS; Qt's widget dialog in ``Directory`` mode lists
        folders in ordinary item views, and an item view can be told to take
        an extended selection.  That is the whole trick, and it is why the
        dialog is built here rather than called: the views exist only once
        the dialog does.

        **Parented to nothing on purpose.**  A Qt style sheet propagates down
        the parent chain, window flag or not, and this window's page ground
        would land on the dialog's tree over the platform's text colour.  So
        the dialog stands alone and is made application-modal instead, which
        is the only property the parent was buying.
        """
        dlg = QFileDialog(None, title, start)
        dlg.setFileMode(QFileDialog.Directory)
        dlg.setOption(QFileDialog.ShowDirsOnly, True)
        dlg.setOption(QFileDialog.DontUseNativeDialog, True)
        dlg.setWindowModality(Qt.ApplicationModal)
        for view in dlg.findChildren(QListView) + dlg.findChildren(QTreeView):
            view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        return dlg

    def pick_folders(self, title: str) -> list:
        dlg = self.folder_dialog(title)
        try:
            if dlg.exec() != QDialog.Accepted:
                return []
            return [p for p in dlg.selectedFiles() if p]
        finally:
            dlg.deleteLater()

    def add_root(self):
        """The one Qt-drawn surface in the app, and unavoidably so.

        Everything else is painted, but a folder browser cannot be — §11.5
        names ``getExistingDirectory`` for exactly this reason.  Since
        2026-09-24 it is ``folder_dialog`` instead, so that several folders
        can be chosen in one visit; each is added on its own terms, and one
        refusal does not cost the others.
        """
        if not self._config_writable():
            return
        paths = self.pick_folders("Add root folders")
        if not paths:
            return
        self.add_root_paths(paths)

    def add_root_paths(self, paths) -> int:
        """Add every folder in ``paths``; return how many were added.

        One save at the end, not one per folder: ``save`` is tmp-then-replace
        on the one file nothing can rebuild, and there is no reason to write
        it four times for four folders chosen together.  A refused folder is
        reported and skipped — the nested-root rule (§11.5) is per folder,
        and the person chose the others too.
        """
        added = []
        revived = set()
        for path in paths:
            try:
                # The id this folder had if it was a root before, so a
                # Remove-then-Add finds its files, probes, matches and pins
                # instead of indexing the drive a second time (§11.5,
                # 2026-09-25).  None when the database has never met it.
                old_id = local_scan.retired_root_id(self.layout.local_db, path)
                root = self.cfg.add_root(path, root_id=old_id)
                if old_id and root.root_id == old_id:
                    revived.add(root.root_id)
                added.append(root)
            except local_config.ConfigError as exc:
                # A nested root is refused at config time, not de-duplicated
                # at walk time: a file reachable from two roots has two valid
                # keys and nothing afterwards can pick one (§11.5).  The
                # refusal sentence is written for a person, so it goes
                # straight to the readout.
                self.readout.append(str(exc), strong=True)
        if not added:
            return 0
        if not self._save():
            # The file still holds the old list, so the window must too.
            for root in added:
                self.cfg.remove_root(root.root_id)
            return 0
        for root in added:
            if root.root_id in revived:
                self.readout.append(
                    f"Root folder added back — {root.root_path} keeps its "
                    f"files, matches and pins; Scan to bring them out of "
                    f"missing")
            else:
                self.readout.append(f"Root folder added — {root.root_path}")
        self._rebuild_roots()
        self.refresh_gates()
        return len(added)

    def remove_selected_root(self):
        if not self._config_writable():
            return
        root = self.selected_root()
        if root is None:
            self.readout.append("Select a root folder first.")
            return
        self.cfg.remove_root(root.root_id)
        if not self._save():
            return
        self.readout.append(
            f"Root folder removed — {root.root_path}; the next Scan marks "
            f"its files missing (nothing is deleted)")
        self._rebuild_roots()
        self.refresh_gates()

    def edit_selected_root(self):
        """Re-point a root, keeping its id.

        Not optional, and not the same as add-then-remove: a new root gets a
        new ``root_id``, every file under it looks new, and the whole drive is
        re-probed and re-matched from scratch.  This is how a drive-letter
        change is repaired (§11.5).
        """
        if not self._config_writable():
            return
        root = self.selected_root()
        if root is None:
            self.readout.append("Select a root folder first.")
            return
        path = QFileDialog.getExistingDirectory(self, "Re-point this root folder",
                                                root.root_path)
        if not path:
            return
        try:
            self.cfg.repoint_root(root.root_id, path)
        except local_config.ConfigError as exc:
            self.readout.append(str(exc), strong=True)
            return
        if not self._save():
            return
        self.readout.append(f"Root folder re-pointed — {path}")
        self._rebuild_roots()
        self.refresh_gates()

    # ----------------------------------------------------- §11.5 exclusions
    def open_exclude(self):
        """Window 11, built once and re-presented — Window 8's own lifecycle.
        ``set_config`` on every open, because Add, Remove and Edit all change
        what the tree should list."""
        if self.exclude_window is None:
            self.exclude_window = ExcludeWindow(self)
            self.exclude_window.exclusion_toggled.connect(
                self._on_exclusion_toggled)
        self.exclude_window.set_config(self.cfg)
        self.exclude_window.present()

    def _on_exclusion_toggled(self, root_id: str, rel: str, on: bool):
        """Window 11 reports; this window writes (§11).

        The same gate and the same save as every other root edit, and the
        same rule on failure: ``self.cfg`` is what the band is drawn from, so
        a tick the file did not take is put back before anything repaints.
        """
        if not self._config_writable():
            return
        if self.local_job.busy or self.online_job.busy:
            # Add, Remove and Edit are greyed while a job runs; Window 11 may
            # already be open, so its tick is refused here with the same
            # sentence, and ``refresh`` puts the diamond back where the file
            # says it is.
            self.readout.append(self._gate_note, strong=True)
            if self.exclude_window is not None:
                self.exclude_window.refresh()
            return
        root = self.cfg.root_by_id(root_id)
        if root is None:
            return
        before = list(root.excluded_subfolders)
        try:
            self.cfg.set_excluded(root_id, rel, on)
        except local_config.ConfigError as exc:
            self.readout.append(str(exc), strong=True)
            return
        if not self._save():
            root.excluded_subfolders = before
        else:
            shown = os.path.join(root.root_path, *rel.split("/"))
            self.readout.append(
                "Folder %s — %s" % ("excluded" if on else "included again",
                                    shown))
        self._rebuild_roots()
        if self.exclude_window is not None:
            self.exclude_window.refresh()

    # ----------------------------------------------------------------- misc
    # ----------------------------------------------------- §11.8 the backup
    def backup_note(self) -> str:
        """What the row says on its right: where, and when last."""
        prefs = self.preferences
        folder = prefs.backup_folder if prefs is not None else ""
        if not folder:
            return "no folder chosen — click to choose one and back up"
        when = prefs.backup_last or "never"
        if when != "never":
            when = when.replace("T", " ")
        return "%s · last %s" % (folder, when)

    def refresh_backup(self):
        self.backup_row.set_trailing(self.backup_note())
        self.update()

    def choose_backup_folder(self) -> bool:
        """The OS folder picker, for ``add_root``'s reason: choosing a folder
        is the one thing this app cannot draw better than the shell."""
        start = (self.preferences.backup_folder
                 if self.preferences is not None else "") or ""
        path = QFileDialog.getExistingDirectory(
            self, "Choose a folder for backups", start)
        if not path:
            return False
        if self.preferences is not None:
            self.preferences.set_backup_folder(path)
        self.refresh_backup()
        return True

    def back_up_now(self):
        """One zip, now.  With no folder chosen the press chooses one first —
        the row promises a backup, and a row that opens a picker and stops
        would be a row that lied."""
        prefs = self.preferences
        if prefs is None:
            return
        if not prefs.backup_folder and not self.choose_backup_folder():
            return
        try:
            target, names = backup_module.make_backup(
                self.layout.root if self._data_dir else None,
                prefs.backup_folder, prefs.backup_keep)
        except Exception as exc:
            self._backup_note = "Backup failed: %s" % exc
            self.readout.append(self._backup_note)
            self.refresh_backup()
            return
        import datetime
        prefs.note_backup(datetime.datetime.now().isoformat(timespec="minutes"))
        self._backup_note = str(target)
        self.readout.append("Backed up %d file(s) to %s"
                            % (len(names), target))
        self.refresh_backup()

    def present(self):
        self.show()
        self.setWindowState(
            self.windowState() & ~Qt.WindowMinimized | Qt.WindowActive)
        self.raise_()
        self.activateWindow()
