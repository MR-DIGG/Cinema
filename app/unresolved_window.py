"""Window 8 — Unresolved files.  ``LAYOUT.md`` §22.

The 273 files Match refused, and ten catalogue titles for each, shaded by how
much of the answer each one holds.  Opened from Manage Data's fifth band,
never from Settings: what is parked is a property of the last Match, and this
is the only window in the app that can change what the next one does.

**Three decisions shape everything below.**

*The unit is a decision, not a file.*  Parked files arrive in folders — the
live library's 273 are 91 items, and six of those items are 188 of the files.
A list of 273 rows would be a list of the same sentence typed a hundred times.

*The shade is a share, not a score.*  `match.suggest` computes it and its
docstring carries the argument; what matters here is that the number on screen
and the ink behind it are the same quantity, and that `match_score` is printed
beside it rather than instead of it.

*Nothing here edits the library.*  Every press writes one row of user data to
`matched_data.db` and the next Match reads it (`match_decisions.py`).  The
window says so in the footer, because a person who has just fixed forty files
and sees the library unchanged will otherwise conclude the window is broken.

**A fourth, added 2026-08-27: the window has two lists, and the second one is
not a filter over the first.**  *Waiting* is what Match could not place;
*Decided* is what a person told it.  They cannot be one list because a decision
that has been through a Match removes its own file from `matched_unresolved_file`
— so the moment a pick takes effect it leaves the waiting list for ever, while
the pin it wrote stays on disk and is re-applied on every run.  That is why a
wrong pick used to be unreachable: `clear` worked, and the only door to it was
a row in a list the file had already left.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QRectF, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QPainter, QPen
from PySide6.QtWidgets import QLineEdit, QWidget

from . import theme
from .match_decisions import MatchDecisions, ParkedItem
from .local_data import paths as local_paths
from .local_data.match import parse as match_parse
from .local_data.match import suggest as match_suggest
from .widgets import (FacetButton, HexButton, SettingsRow, TextAction,
                      diamond, draw_text, font_for, paint_row, text_width)

#: Which list the left column is showing.  Two names rather than a boolean
#: because both appear on screen as words and in the smoke test as arguments,
#: and ``waiting=False`` reads as nothing at all at a call site.
LIST_WAITING = "waiting"
LIST_DECIDED = "decided"

#: Which face the RIGHT column is showing.  The ten suggestion slots are the
#: most expensive geometry in the window, and the file list needs exactly the
#: same ten -- so it borrows them rather than growing the window by 400 px for
#: a panel only wanted while a person is working out what a folder IS.  Same
#: idiom as the left column's two lists: a toggle that names what is under it.
FACE_SUGGESTIONS = "suggestions"
FACE_FILES = "files"

#: How a reject_reason reads to a person.  A display table, so renaming a
#: phrase never touches a row — §17.4's rule for the enjoyment steps.
REASON_TEXT = {
    "below_margin": "two answers",
    "below_score": "under the bar",
    "no_candidate": "nothing found",
    "unparsed": "unreadable",
}

#: What a filename looks like when it is NOT an episode.  Matched against the
#: stem rather than the folder, because these arrive one at a time inside
#: folders that are otherwise fine -- `OP & END.mkv` sits among forty real
#: episodes and the folder around it says nothing about it.
#:
#: **This names a SHAPE and never a verdict.**  Nothing here decides anything
#: or is written anywhere; it is printed so a person can see that the
#: twenty-two files they are being asked one question about are not
#: twenty-two of the same thing.  Order matters only in that the first match
#: wins, and `clip` is first because it is the one that is never a title.
FILE_SHAPES = (
    ("clip", re.compile(r"(?:^|[\s._-])(?:ncop|nced|nc|op|ed|opening|ending|"
                        r"creditless|promo|preview|teaser|trailer|pv|cm)"
                        r"(?:$|[\s._\-0-9&])", re.I)),
    ("film", re.compile(r"(?:^|[\s._-])(?:movie|film|gekijouban)"
                        r"(?:$|[\s._-]|\d)", re.I)),
    ("special", re.compile(r"(?:^|[\s._-])(?:special|specials|ova|oad|omake|"
                           r"short|recap|memorial|extra|extras|bts|gag|"
                           r"blooper|bloopers|outtake|outtakes|featurette|"
                           r"featurettes|interview|interviews|deleted|"
                           r"behind)(?:$|[\s._-])", re.I)),
)


def file_shape(name: str) -> str:
    """``clip`` | ``film`` | ``special`` | ``episode`` for one filename."""
    stem = str(name or "").rsplit(".", 1)[0]
    for label, pattern in FILE_SHAPES:
        if pattern.search(stem):
            return label
    return "episode"


#: Ten written out.  The label says how many there ARE, because "ten most
#: likely" over two rows is the window lying about its own work.
_COUNT_WORD = ("no", "one", "two", "three", "four", "five", "six", "seven",
               "eight", "nine", "ten")


def _plural(count: int, noun: str, plural: str = "") -> str:
    """`1 folder`, `6 folders`.  A count printed with the wrong noun reads as
    a bug in the count, which is the one number on this screen nobody should
    have to doubt.

    ``plural`` is for the nouns an appended *s* gets wrong — *matches*, not
    *matchs*.  Spelled at the call site rather than guessed from the ending,
    because a rule that added *es* after *ch* would then be wrong about
    *epochs*, and this window has two irregular nouns in it, not a language.
    """
    if count == 1:
        return "%d %s" % (count, noun)
    return "%d %s" % (count, plural or noun + "s")


def _under(item, tail: str) -> str:
    """A path a person recognises: the root's own path, not its id."""
    base = item.root_path or item.root_id
    return "%s\\%s" % (base.rstrip("\\/"), tail.replace("/", "\\"))


def item_path(item):
    """The real path a row stands for, or ``None`` if the root is unknown.

    A file item answers with the file; a folder item with the folder.  Built
    from `root_path` — the configured root — because `root_id` is a surrogate
    and names nothing on disk.  Returns ``None`` rather than a half-path when
    the root is missing, so a caller cannot open the wrong thing.
    """
    if not getattr(item, "root_path", ""):
        return None
    root = Path(item.root_path)
    if item.item_scope == "folder":
        rel = item.folder_rel or item.label
    elif item.files:
        rel = item.files[0].rel_path
    else:
        return None
    return root.joinpath(*str(rel).replace("\\", "/").split("/"))


def reveal(path) -> bool:
    """Show ``path`` in the desktop's own file manager.  True if a call was made.

    **Windows gets `explorer /select,` and everything else gets the containing
    folder**, because only Explorer will highlight the file itself and there is
    no portable way to ask for that.  `CREATE_NO_WINDOW` for the reason every
    ffprobe call in this project has it: a console flashing up over a GUI reads
    as a crash.

    Nothing here raises.  A missing drive, a renamed folder and a file deleted
    since the last Scan are all ordinary states of a library window, and none of
    them is worth an exception over a convenience gesture.
    """
    if path is None:
        return False
    target = Path(path)
    if not target.is_absolute():
        # A relative path means the root was never configured or the join went
        # wrong.  Walking its parents ends at "." — the folder the app happens
        # to have been launched from — and opening that is worse than nothing.
        return False
    if not target.exists():
        # Fall back to the nearest ancestor that does — a file moved out of a
        # folder that still exists is the common case, and opening that folder
        # is more use than doing nothing.  **Bounded to three levels**: an
        # unbounded walk ends at `C:\\` for a drive that is not plugged in,
        # and opening the whole disk answers a question nobody asked.
        target = next((p for p in list(target.parents)[:3] if p.exists()), None)
        if target is None:
            return False
        select = False
    else:
        select = target.is_file()
    try:
        if sys.platform.startswith("win"):
            args = (["explorer", "/select,", str(target)] if select
                    else ["explorer", str(target)])
            subprocess.Popen(args, creationflags=0x08000000)  # CREATE_NO_WINDOW
            return True
        folder = target.parent if select else target
        return QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
    except Exception:
        return False


def title_differs(item) -> bool:
    """Does the chosen title say something the file's own name does not?

    **The one thing that makes a list of 106 decisions searchable.**  Measured
    on the live library 2026-08-27: 70 of the 98 pins chose the title the name
    already read as — *Coco · 2017.mkv* pinned to *Coco* — and 28 chose
    something else.  A wrong pick is a pick that disagrees with the name, so
    those 28 are where one hides and the 70 are noise.  The row draws this one
    in accent and the rest as a word, which turns nine screens of scrolling
    into a look for coloured text.

    Read through `parse.normalise` and not by string equality, because
    *AI Artificial Intelligence · 2001.mp4* → *A.I. Artificial Intelligence* is
    the same title spelled two ways and must not be flagged, while
    *Bubblegum Crisis (1987-1991)* → *Bubblegum Crash* is two different OVAs
    and must be.
    """
    if item.decision != "pinned" or not item.decided_title:
        return False
    source = (item.files[0].file_name
              if item.item_scope == "file" and item.files else item.label)
    guess = match_parse.guess_from_name(str(source or ""))
    here = match_parse.normalise(guess.title or "")
    return bool(here) and here != match_parse.normalise(item.decided_title)


def _minutes(seconds) -> str:
    return f"{round(seconds / 60):,} min" if seconds else "length unknown"


def _votes(count: int) -> str:
    if not count:
        return "no votes"
    return f"{round(count / 1000):,}k votes" if count >= 1000 else f"{count} votes"


# ============================================================ the left column

class ParkedRow(FacetButton):
    """One decision waiting: a folder, or a file on its own.

    **A folder is not marked with a glyph.**  Four invented glyphs is the
    mistake §11.1 refused for the settings rows, and a folder here is already
    distinguishable by the only thing that matters about it — the row says
    "102 files" where a single file says why it parked.
    """

    #: The row was double-clicked — show me this on disk.  A separate signal
    #: and not a mode on ``clicked``: the first click of a double click still
    #: selects, which is what makes the gesture free to add.
    double_clicked = Signal()

    def __init__(self, item, mode=LIST_WAITING, parent=None):
        super().__init__(parent)
        self.item = item
        #: Which list this row is in.  Carried explicitly rather than inferred
        #: from `item.decision`, because a *waiting* row can also be decided —
        #: that is the state between a press and the next Match — and the two
        #: mean opposite things about what the row should say.
        self.mode = mode
        self._selected = False
        self.setFixedHeight(theme.SET_ROW_H)
        self.setAccessibleName(item.label)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def set_selected(self, on: bool):
        if self._selected != on:
            self._selected = on
            self.update()

    def trailing(self) -> str:
        """What the right of the row says — and it answers a different question
        in each list.

        *Waiting* asks **why is this here**: a count when the row is a folder,
        Match's reason when it is one file, the decision once one is made.
        *Decided* asks **what did I say**, because that is the only thing a
        person hunting a wrong pick is reading for.
        """
        if self.mode == LIST_DECIDED:
            if self.item.decision == "dismissed":
                return "not a title"
            if title_differs(self.item):
                return self.item.decided_title
            return self.item.decided_title and "matched" or self.item.decided_tconst
        if self.item.decision == "pinned":
            return "matched"
        if self.item.decision == "dismissed":
            return "not a title"
        if self.item.parked_count > 1:
            return f"{self.item.parked_count} files"
        reasons = self.item.reasons
        return REASON_TEXT.get(next(iter(reasons), ""), "")

    def trailing_ink(self) -> str:
        """Accent means *look at this one*, in both lists, and it has to mean
        only that.

        In *waiting* the interesting rows are the decided ones — the work
        already done.  In *decided* every row is decided, so marking them all
        would mark nothing; there the interesting rows are the ones whose title
        disagrees with the file's own name, plus any decision the library has
        not caught up with yet.
        """
        if self.mode == LIST_DECIDED:
            return (theme.ACCENT_BASE
                    if title_differs(self.item)
                    or not self.item.decision_applied
                    else theme.TEXT_TERTIARY)
        return (theme.ACCENT_BASE if self.item.decision
                else theme.TEXT_TERTIARY)

    def paint_body(self, p: QPainter):
        """Selection and hover are two states and two looks — `RootRow`'s fix.

        The same spelling as the root list and the Log ledger: hover fills,
        selection fills *and* takes an accent bar at the leading edge.  A row
        that is already decided drops to TEXT_TERTIARY rather than being
        removed from the list, because a list that shortens under the pointer
        moves the next row into the place the last press just landed.

        **That greying is a *waiting* rule and does not travel.**  Every row in
        the decided list is decided; dimming all of them would say "this list
        is spent" about the only list in the window whose rows are all live.
        """
        box = QRectF(self.rect())
        dim = bool(self.item.decision) and self.mode != LIST_DECIDED
        if self._selected and not self.hot:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
            p.drawRect(box)
        paint_row(p, box, self.item.label, self.hot, pad=theme.SP_M,
                  role=theme.T_TILE_TITLE,
                  ink=theme.TEXT_TERTIARY if dim else theme.TEXT_PRIMARY)

        trailing = self.trailing()
        if trailing:
            draw_text(p, QRectF(box.left(), box.top(),
                                box.width() - theme.SP_M, box.height()),
                      trailing, theme.T_TILE_META, self.trailing_ink(),
                      Qt.AlignRight | Qt.AlignVCenter, elide=True)
        if self._selected:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
            p.drawRect(QRectF(box.left(), box.top(), theme.ROW_MARK_W,
                              box.height()))
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawRect(box.adjusted(1, 1, -1, -1))


# =========================================================== the right column

class ParkedFileRow(FacetButton):
    """One parked file, by name, with what the parser actually read off it.

    **The window could not show a filename until this existed.**  A folder row
    said `Sailor Moon — 22 files`, the evidence panel said the folder reads as
    *Sailor Moon*, and both were true while neither said that the twenty-two
    were nine opening clips, five compilations and eight films.  A decision
    about files nobody can see is not a decision.

    Two lines, the same shape as `RenameRow` in §23.4 and for the same reason:
    the name on disk above, what was made of it below, so the comparison is
    vertical and does not have to be held in the head.

    The tick is `SET_MARK`, the app's one spelling of *this one is chosen*, and
    it is on by default -- the common answer is still "yes, all of these", and
    this row exists for the times it is not.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(round(theme.SET_ROW_H))
        self._file = None
        self._ticked = True
        self._show_folder = False

    def parked_file(self):
        return self._file

    def ticked(self) -> bool:
        return bool(self._ticked and self._file is not None)

    def set_ticked(self, on: bool):
        self._ticked = bool(on)
        self.update()

    def reading(self) -> str:
        """What Match made of this one file, in words rather than in tokens.

        `no title read` is the line that matters: it is why the file parked,
        and it is what tells a person the file is a clip rather than an episode
        Match was careless about.
        """
        found = self._file
        if found is None:
            return ""
        bits = []
        if found.guess_title:
            bits.append("\u201c%s\u201d" % found.guess_title)
            if found.guess_year:
                bits.append("\u00b7 %d" % found.guess_year)
        else:
            bits.append("no title read")
        why = REASON_TEXT.get(found.reject_reason, found.reject_reason or "")
        if why:
            bits.append("\u00b7 " + why)
        if found.reject_reason == "below_score" and found.best_score:
            bits.append("%.2f" % found.best_score)
        return " ".join(bits)

    def set_file(self, found, ticked: bool = True, show_folder: bool = False):
        self._file = found
        self._ticked = ticked
        self._show_folder = show_folder
        self.setVisible(found is not None)
        self.setAccessibleName(found.file_name if found else "")
        self.update()

    def folder_note(self) -> str:
        """The folder this file is actually in — the answer to *why is this
        here*, when a group spans seven of them.

        **Printed only when the group spans more than one.**  Repeating
        `Grimm - Extras` down a list of three files that are all in
        `Grimm - Extras` is the row saying nothing, in the space where it could
        be saying something.
        """
        if not self._show_folder:
            return ""
        parts = self._file.folder_parts if self._file else []
        return parts[-1] if parts else ""

    def paint_body(self, p: QPainter):
        if self._file is None:
            return
        box = QRectF(0, 0, self.width(), self.height())
        if self.hot:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL_HOVER)))
            p.drawRect(box)

        mark = theme.SET_MARK
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor(theme.ACCENT_BASE) if self._ticked
                          else QColor(*theme.LINE_CONTROL_RGBA)))
        p.drawPolygon(diamond(QRectF(theme.SP_M,
                                     box.center().y() - mark / 2.0,
                                     mark, mark)))

        left = theme.SP_M + mark + theme.SP_M
        folder = self.folder_note()
        tail = text_width(folder, theme.T_MICRO) + theme.SP_L if folder else 0
        width = max(0.0, box.width() - left - theme.SP_M - tail)
        block = theme.T_TILE_TITLE.px + theme.SP_HAIR + theme.T_TILE_META.px
        top = box.top() + (box.height() - block) / 2.0

        draw_text(p, QRectF(left, top, width, theme.T_TILE_TITLE.px),
                  self._file.file_name, theme.T_TILE_TITLE,
                  theme.TEXT_PRIMARY if self._ticked else theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        draw_text(p, QRectF(left, top + theme.T_TILE_TITLE.px + theme.SP_HAIR,
                            width, theme.T_TILE_META.px),
                  self.reading(), theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        if folder:
            draw_text(p, QRectF(box.right() - tail - theme.SP_M, box.top(),
                                tail, box.height()),
                      folder, theme.T_MICRO, theme.TEXT_TERTIARY,
                      Qt.AlignRight | Qt.AlignVCenter, elide=True)
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawRect(box.adjusted(1, 1, -1, -1))


class SuggestionRow(FacetButton):
    """One catalogue title, with its share drawn behind it.

    The ground is ``ACCENT_BASE`` at an alpha between ``UNRES_SHADE_FLOOR`` and
    ``UNRES_SHADE_TOP``, linear in the share.  **The figure is printed as well**
    — §21.3's rule, and for its reason: a ramp can be read down a column but
    not across a gap, and the two rows a person is actually comparing are
    usually not adjacent.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.suggestion = None
        self._selected = False
        #: This row is the answer already on record — the decided list's
        #: "you chose this one".  **Not the same as `_selected`**, which means
        #: *you have just clicked this and Match will write it*.  Both can be
        #: true at once and they must stay two marks: a person changing their
        #: mind needs to see the old answer and the new one together.
        self._current = False
        self.setFixedHeight(theme.SET_ROW_H)

    def set_suggestion(self, suggestion):
        self.suggestion = suggestion
        self._selected = False
        self._current = False
        self.setVisible(suggestion is not None)
        self.setAccessibleName(suggestion.title if suggestion else "")
        self.update()

    def set_selected(self, on: bool):
        if self._selected != on:
            self._selected = on
            self.update()

    def set_current(self, on: bool):
        if self._current != on:
            self._current = on
            self.update()

    def is_current(self) -> bool:
        return self._current

    def shade_alpha(self) -> float:
        if self.suggestion is None:
            return 0.0
        share = max(0.0, min(1.0, float(self.suggestion.share)))
        return (theme.UNRES_SHADE_FLOOR
                + (theme.UNRES_SHADE_TOP - theme.UNRES_SHADE_FLOOR) * share)

    def meta_line(self) -> str:
        s = self.suggestion
        if s is None:
            return ""
        parts = ["series" if s.media_kind == "tv" else "film"]
        if s.runtime_min:
            parts.append(f"{s.runtime_min} min")
        parts.append(_votes(s.votes))
        if s.directors:
            parts.append(s.directors)
        return " · ".join(parts)

    def paint_body(self, p: QPainter):
        s = self.suggestion
        if s is None:
            return
        box = QRectF(self.rect())
        tint = QColor(theme.ACCENT_BASE)
        tint.setAlphaF(self.shade_alpha() * (1.35 if self.hot else 1.0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(tint))
        p.drawRect(box)

        pad = theme.SP_M
        figure_left = box.right() - theme.UNRES_FIG_W - pad
        text_w = figure_left - box.left() - 2 * pad
        # Two lines, centred as a block: T_TILE_TITLE over T_TILE_META with
        # SP_HAIR between them — a tile's own stack, at row scale.
        block = theme.T_TILE_TITLE.px + theme.SP_HAIR + theme.T_TILE_META.px
        top = box.top() + (box.height() - block) / 2.0
        title = s.title or s.tconst
        year = f"  {s.year}" if s.year else ""
        draw_text(p, QRectF(box.left() + pad, top, text_w,
                            theme.T_TILE_TITLE.px),
                  title + year, theme.T_TILE_TITLE, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        draw_text(p, QRectF(box.left() + pad,
                            top + theme.T_TILE_TITLE.px + theme.SP_HAIR,
                            text_w, theme.T_TILE_META.px),
                  self.meta_line(), theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)

        # The figure block says how much of the answer this row holds — except
        # on the row that IS the answer, where there is no comparison to
        # report and the word replaces the number.  Printing `0%` there would
        # be a share this row never competed for, drawn in the same place as
        # shares that mean something.
        share = s.share * 100.0
        draw_text(p, QRectF(figure_left, top, theme.UNRES_FIG_W,
                            theme.T_TILE_TITLE.px),
                  "chosen" if self._current
                  else (f"{share:.0f}%" if share >= 10 else f"{share:.1f}%"),
                  theme.T_LEGEND,
                  theme.ACCENT_BASE if self._current else theme.TEXT_PRIMARY,
                  Qt.AlignRight | Qt.AlignVCenter)
        # Likewise the score: `match_score` is what `resolve` computed against
        # this file, and `for_tconst` never ran one.  A printed `0.00` there
        # reads as "scored, and scored nothing".
        draw_text(p, QRectF(figure_left,
                            top + theme.T_TILE_TITLE.px + theme.SP_HAIR,
                            theme.UNRES_FIG_W, theme.T_TILE_META.px),
                  (f"{s.match_score:.2f} · {s.found_by}" if s.match_score
                   else str(s.found_by or "")),
                  theme.T_TILE_META, theme.TEXT_TERTIARY,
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


# ================================================================ the window

class UnresolvedWindow(QWidget):
    """Window 8.  A ``Qt.Window`` parented to Manage Data, built once.

    Parented to **Manage Data** and not to `MainWindow`, unlike Window 4
    itself: a stage running must survive Settings closing (§11.4.4), but there
    is nothing here to survive — the window holds two read-only connections and
    writes one row at a time.  Closing the window it was opened from should
    take it with it, and a ``Qt.Window`` child does exactly that.
    """

    #: A decision was written.  Manage Data re-reads its count; nothing else
    #: listens, because nothing else may act on a pin until Match has run.
    decisions_changed = Signal()

    def __init__(self, parent=None, data_dir=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle(f"{theme.APP_NAME} — Unresolved files")
        self.setFixedSize(theme.UNRES_W, theme.UNRES_H)
        self.setStyleSheet(f"background: {theme.SURFACE_PAGE};")
        self.setFocusPolicy(Qt.StrongFocus)

        self.layout = local_paths.Layout(data_dir)
        self.decisions = MatchDecisions(data_dir)
        self._suggester = None
        #: Which list is on the left.  Opens on *waiting*, always: that is what
        #: the window is for and what Manage Data's band counted to get a
        #: person here.  *Decided* is the door back to work already done.
        self._mode = LIST_WAITING
        self.items = []
        self.rows = []
        self._scroll = 0
        self._selected = -1
        self._picked = -1
        self._suggestions = []
        self._sug_scroll = 0
        #: How many suggestions to ask for.  Reset to `UNRES_ROWS` on every
        #: selection: *More* is about the row in front of you, and carrying a
        #: widened list to the next file would answer a question nobody asked.
        self._want = theme.UNRES_ROWS
        self._pool = 0
        self._note = ""
        self._searching = ""

        self.sug_rows = []
        for _ in range(theme.UNRES_ROWS):
            row = SuggestionRow(self)
            row.clicked.connect(lambda _=False, r=row: self._pick_row(r))
            row.hide()
            self.sug_rows.append(row)

        # The same ten slots, the other face.
        self.file_rows = []
        for _ in range(theme.UNRES_ROWS):
            row = ParkedFileRow(self)
            row.clicked.connect(lambda _=False, r=row: self._toggle_file(r))
            row.hide()
            self.file_rows.append(row)
        self._face = FACE_SUGGESTIONS
        self._file_scroll = 0
        #: file_ids the person has UNticked on the current row.  A set of what
        #: was turned OFF rather than of what is on, so a group that grows
        #: between reloads keeps its new files ticked: the default has to
        #: survive the list changing underneath it.
        self._untick = set()

        self.suggestions_action = TextAction("Suggestions", self, theme.T_MICRO)
        self.suggestions_action.clicked.connect(
            lambda: self.set_face(FACE_SUGGESTIONS))
        self.files_action = TextAction("Files", self, theme.T_MICRO)
        self.files_action.clicked.connect(lambda: self.set_face(FACE_FILES))

        # **Split writes nothing, so it is not a verb.**  It rewrites the LIST,
        # turning one impossible question into several answerable ones, and it
        # is offered only where it would change something (§11.4.10): a folder
        # group whose files sit in more than one folder.
        self.split_action = TextAction("Split by folder", self)
        self.split_action.clicked.connect(self.split_current)
        self.split_action.hide()

        self.match_button = HexButton("Match", None, theme.UNRES_BTN_W,
                                      theme.SHAPE_ACTION, self)
        self.match_button.clicked.connect(self.commit_match)
        self.dismiss_action = TextAction("Not a title", self)
        self.dismiss_action.clicked.connect(self.commit_dismiss)
        self.skip_action = TextAction("Skip", self)
        self.skip_action.clicked.connect(self.skip)
        # One slot, never both occupants — Manage Data's Cancel/Re-probe rule
        # (§11.4.10).  Skip is the idle affordance, Undo the decided one.
        self.undo_action = TextAction("Undo", self)
        self.undo_action.clicked.connect(self.undo)
        self.undo_action.hide()

        # Ten more, on the label row rather than in the footer: the footer
        # holds the three verbs that DECIDE, and this one only changes what is
        # on offer.  It disappears when the pool is exhausted, so a press that
        # cannot add anything is never available (§11.4.10's rule).
        self.more_action = TextAction("More", self)
        self.more_action.clicked.connect(self.show_more)
        self.more_action.hide()

        # Which season of the chosen title this FOLDER is.  It sits beside the
        # footer's verbs rather than among them because it decides nothing on
        # its own: it changes what `Match` will write, exactly as `More`
        # changes what is on offer.
        #
        # **It exists because a pin could previously say only which series.**
        # IMDb files whole sub-series as seasons of a parent -- *Alicization*
        # is Sword Art Online 3, *To The Top* is Haikyuu!! 4 -- and pinning
        # those to the parent lands every episode on season 1, on top of the
        # real season 1.  Match derives the season from the catalogue's air
        # years where it can (`folder_pass.place_seasons`); this is the
        # override for where it cannot, and the correction for where it did.
        #
        # Folders only, and never on a file row: `place_seasons` reads folder
        # keys, so a season on a file pin would be stored and then ignored.
        self.season_action = TextAction("Season —", self)
        self.season_action.clicked.connect(self.cycle_season)
        self.season_action.hide()
        self._season = None

        # The two lists, as the label of the left column rather than as a
        # control beside it.  A toggle here is naming what is under it, which
        # is what that row was already doing with the words "What is parked".
        # Tone and not label colour carries which one is live: `TextAction`
        # spends its label on hover (§20) and has exactly one other thing it
        # can colour, so borrowing the label would cost the hover state.
        self.waiting_action = TextAction("Waiting", self, theme.T_MICRO)
        self.waiting_action.clicked.connect(
            lambda: self.set_mode(LIST_WAITING))
        self.decided_action = TextAction("Decided", self, theme.T_MICRO)
        self.decided_action.clicked.connect(
            lambda: self.set_mode(LIST_DECIDED))

        self.search = QLineEdit(self)
        self.search.setPlaceholderText("Search the catalogue — Enter")
        self.search.setFont(font_for(theme.T_BODY))
        self.search.setFixedWidth(theme.UNRES_SEARCH_W)
        self.search.setStyleSheet(
            "QLineEdit { background: %s; border: none; "
            "border-bottom: %spx solid %s; color: %s; padding: 4px 8px; }"
            % (theme.SURFACE_CONTROL, theme.UNDERLINE_W, theme.LINE_CONTROL,
               theme.TEXT_PRIMARY))
        self.search.returnPressed.connect(self.run_search)

        self.reload()

    # =============================================================== geometry
    # Named so the window and the smoke test cannot each do the addition and
    # get different answers — §11.4.7's rule, and §22.2's table.
    def content_rect(self) -> QRectF:
        pad = theme.SET_PAD
        return QRectF(pad, pad, self.width() - 2 * pad, self.height() - 2 * pad)

    def body_top(self) -> float:
        return theme.SET_PAD + theme.SET_HEADER_H

    def list_top(self) -> float:
        return self.body_top() + theme.T_MICRO.px + theme.SP_SM

    def evidence_top(self) -> float:
        return self.body_top()

    def evidence_rule_y(self) -> float:
        return self.evidence_top() + theme.UNRES_EV_H + theme.SP_XL

    def suggestions_label_y(self) -> float:
        return self.evidence_rule_y() + theme.RULE_W + theme.SP_XL

    def suggestions_top(self) -> float:
        return self.suggestions_label_y() + theme.T_MICRO.px + theme.SP_SM

    def footer_y(self) -> float:
        return self.height() - theme.SET_PAD - theme.SHAPE_ACTION

    def right_x(self) -> float:
        return theme.SET_PAD + theme.UNRES_LIST_W + theme.SP_XL

    def toggle_y(self) -> float:
        """The toggle sits on the left column's label row, vertically centred
        in it — the same seam *More* takes on the right column's."""
        return self.body_top() + (theme.T_MICRO.px
                                  - self.waiting_action.height()) / 2.0

    def resizeEvent(self, event):
        c = self.content_rect()
        self.waiting_action.move(round(c.left()), round(self.toggle_y()))
        self.decided_action.move(
            round(c.left() + self.waiting_action.width() + theme.SP_L),
            round(self.toggle_y()))
        for i, row in enumerate(self.rows):
            row.setFixedWidth(theme.UNRES_LIST_W)
            row.move(round(c.left()),
                     round(self.list_top() + (i - self._scroll)
                           * theme.SET_ROW_H))
            row.setVisible(0 <= (i - self._scroll) < theme.UNRES_LIST_ROWS)
        for i, row in enumerate(self.sug_rows):
            row.setFixedWidth(theme.UNRES_SUG_W)
            row.move(round(self.right_x()),
                     round(self.suggestions_top() + i * theme.SET_ROW_H))
        for i, row in enumerate(self.file_rows):
            row.setFixedWidth(theme.UNRES_SUG_W)
            row.move(round(self.right_x()),
                     round(self.suggestions_top() + i * theme.SET_ROW_H))
        # The two face names sit where the label was, because they ARE the
        # label now -- exactly as Waiting/Decided are the left column's.
        fy = round(self.suggestions_label_y()
                   + (theme.T_MICRO.px - self.suggestions_action.height()) / 2.0)
        self.suggestions_action.move(round(self.right_x()), fy)
        self.files_action.move(
            round(self.right_x() + self.suggestions_action.width()
                  + theme.SP_L), fy)
        self.more_action.move(
            round(self.right_x() + theme.UNRES_SUG_W
                  - self.more_action.width()),
            round(self.suggestions_label_y()
                  + (theme.T_MICRO.px - self.more_action.height()) / 2.0))
        y = self.footer_y()
        self.match_button.move(round(c.left()), round(y))
        self._place_season_action()
        x = c.left() + theme.UNRES_BTN_W + theme.SP_XL
        mid = round(y + (theme.SHAPE_ACTION - self.skip_action.height()) / 2.0)
        self.dismiss_action.move(round(x), mid)
        x += self.dismiss_action.width() + theme.SP_XL
        # One slot, never both occupants (§11.4.10) -- so the slot is as wide
        # as the wider of them, and Split starts after it rather than after
        # whichever happens to be showing.
        self.skip_action.move(round(x), mid)
        self.undo_action.move(round(x), mid)
        x += max(self.skip_action.width(),
                 self.undo_action.width()) + theme.SP_XL
        self.split_action.move(round(x), mid)
        self.search.move(round(c.right() - self.search.width()),
                         round(y + (theme.SHAPE_ACTION
                                    - self.search.height()) / 2.0))
        super().resizeEvent(event)

    # ================================================================== state
    def reload(self):
        """Re-read what is parked.  Called on every present, not just the first.

        Match republishes `matched_data.db` wholesale, so a window holding a
        list from before a run is holding file ids that may not mean the same
        file — the reason `Library` clears its still cache in `open()`.
        """
        self.items = (self.decisions.decided_items()
                      if self._mode == LIST_DECIDED else self.decisions.items())
        self._sync_rows()
        self._scroll = 0
        self._selected = 0 if self.items else -1
        self._refresh_toggle()
        self.select(self._selected)
        self.resizeEvent(None)
        self.update()

    def _sync_rows(self):
        """Rebuild the left column's widgets from `self.items`.

        Extracted from `reload` because `split_current` needs it too: splitting
        changes the LIST without re-reading the database, and a rebuild that
        went back to `decisions.items()` would undo the split on the spot.
        """
        for row in self.rows:
            row.setParent(None)
            row.deleteLater()
        self.rows = []
        for item in self.items:
            row = ParkedRow(item, self._mode, self)
            row.clicked.connect(lambda _=False, r=row: self._select_row(r))
            row.double_clicked.connect(lambda r=row: self.reveal_row(r))
            row.show()
            self.rows.append(row)

    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str):
        """Swap which list the left column holds.

        A full `reload` and not a re-filter: the two lists come from different
        tables, and the decided one has to re-ask the library whether each
        decision has been applied — which is the fact most likely to have
        changed since the window opened, because the thing that changes it is
        a Match the person just ran.
        """
        if mode not in (LIST_WAITING, LIST_DECIDED) or mode == self._mode:
            return
        self._mode = mode
        self.search.clear()
        self.reload()

    def _refresh_toggle(self):
        for action, mode in ((self.waiting_action, LIST_WAITING),
                             (self.decided_action, LIST_DECIDED)):
            action.set_tone(theme.ACCENT_BASE if self._mode == mode
                            else theme.LINE_CONTROL)

    def suggester(self):
        if self._suggester is None:
            self._suggester = match_suggest.Suggester(
                self.layout.match_index, self.layout.online_db)
        return self._suggester

    def closeEvent(self, event):
        if self._suggester is not None:
            self._suggester.close()
            self._suggester = None
        super().closeEvent(event)

    def present(self):
        self.reload()
        self.show()
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------- selection
    def current(self):
        if 0 <= self._selected < len(self.items):
            return self.items[self._selected]
        return None

    def _select_row(self, row):
        self.select(self.rows.index(row))

    def reveal_row(self, row):
        """Double click — show me this on disk.

        The evidence panel already prints the path; this is for the question
        the path does not answer, which is *what else is in there*.  It is the
        only thing in this window that touches anything outside the two
        databases, and it only ever reads.
        """
        self.select(self.rows.index(row))
        reveal(item_path(row.item))

    def select(self, index: int):
        self._selected = index
        self._picked = -1
        self._searching = ""
        self._want = theme.UNRES_ROWS
        self._sug_scroll = 0
        # The season belongs to the ROW, not to the window.  Carrying it across
        # a selection would silently write season 4 onto the next folder
        # somebody pressed Match on -- the one mistake this control could make
        # that nothing on screen would show.
        self._season = self.items[index].decided_season \
            if 0 <= index < len(self.items) else None
        # The ticks belong to the row too, for the season stepper's reason: a
        # file unticked on one group must not silently exclude a file on the
        # next.
        self._untick.clear()
        self._file_scroll = 0
        for i, row in enumerate(self.rows):
            row.set_selected(i == index)
        self._rebuild_suggestions()
        self._refresh_footer()
        self.update()

    def _rebuild_suggestions(self):
        item = self.current()
        self._suggestions = []
        self._note = ""
        if item is None:
            self._show_suggestions()
            return
        engine = self.suggester()
        if not engine.available:
            # The one sentence that is not about this file: there is nothing to
            # search.  §11.4.1's posture — say which stage is owed, never draw
            # an empty list and let the person guess.
            self._note = ("No catalogue to search yet — press Fetch Catalogue, "
                          "then Match, in Manage Data.")
            self._show_suggestions()
            return
        if item.item_scope == "folder":
            self._suggestions = engine.for_folder(
                item.top_label or item.label, kind=self._folder_kind(item),
                want=self._want)
        else:
            parked = item.files[0]
            self._suggestions = engine.for_file(parked.rel_path,
                                                parked.duration_s,
                                                want=self._want)
        self._pool = engine.last_pool
        self._lift_current(item)
        self._show_suggestions()

    def _lift_current(self, item):
        """Put the answer already on record at the top of the list.

        **Where a pin comes from is why this is needed.**  A pin exists
        precisely because the ladder did not reach that title from this file's
        name — so for the pins worth re-examining, the chosen title is usually
        *not* among the ten, and a person asked to check their own answer would
        be shown ten alternatives and no sight of it.  `for_tconst` fetches it
        by id, which is the only way to reach a title nothing here can search
        for.

        It is lifted rather than appended: the row a person is checking is the
        one they should not have to scroll to.  If the ladder did reach it, the
        same object is moved and keeps the share it earned — this must not
        blank a real figure to make room for a word.
        """
        if item is None or item.decision != "pinned" or not item.decided_tconst:
            return
        wanted = item.decided_tconst
        for i, found in enumerate(self._suggestions):
            if found.tconst == wanted:
                if i:
                    self._suggestions.insert(0, self._suggestions.pop(i))
                return
        engine = self.suggester()
        current = engine.for_tconst(wanted) if engine.available else None
        if current is not None:
            self._suggestions.insert(0, current)
            # The pool grew by a title the ladder could not reach, so *More*
            # must not now offer to fetch one that is already on screen.
            self._pool = max(self._pool, len(self._suggestions))

    @staticmethod
    def _folder_kind(item) -> str | None:
        """"tv" when ANY file under the folder parsed as an episode.

        Evidence from one file is evidence about the folder: `parse` only ever
        states "tv" when a season or episode pattern actually fired, so a
        single hit is a fact and the absence of one is not.
        """
        return "tv" if any(f.guess_kind == "tv" for f in item.files) else None

    def _show_suggestions(self):
        """Fill the ten slots from wherever the list is scrolled to.

        **The block stays ten rows tall however long the list gets.**  *More*
        lengthens the list and the slots scroll over it; growing the block
        would move the footer under the pointer between presses, and the press
        it would move is `Not a title` (§22.2).
        """
        item = self.current()
        # Marked by id and not by position, so the mark survives a scroll, a
        # *More* and a typed search — in every one of which the chosen title
        # may reappear at a different index, or not at all.
        on_record = (item.decided_tconst
                     if item is not None and item.decision == "pinned" else "")
        limit = max(0, len(self._suggestions) - theme.UNRES_ROWS)
        self._sug_scroll = max(0, min(limit, self._sug_scroll))
        for i, row in enumerate(self.sug_rows):
            index = self._sug_scroll + i
            found = (self._suggestions[index]
                     if index < len(self._suggestions) else None)
            row.set_suggestion(found)
            row.set_selected(index == self._picked)
            row.set_current(found is not None and bool(on_record)
                            and found.tconst == on_record)
        files = self.shown_files()
        many_folders = len({tuple(f.folder_parts) for f in files}) > 1
        limit_f = max(0, len(files) - theme.UNRES_ROWS)
        self._file_scroll = max(0, min(limit_f, self._file_scroll))
        for i, row in enumerate(self.file_rows):
            index = self._file_scroll + i
            found = files[index] if index < len(files) else None
            row.set_file(found, found is not None
                         and found.file_id not in self._untick,
                         show_folder=many_folders)

        # One face at a time, and the hiding is done HERE rather than in the
        # toggle: both faces are refilled by every reload, every selection and
        # every search, and a visibility rule that lived only in `set_face`
        # would be missed by all three.
        showing_files = self._face == FACE_FILES
        for row in self.file_rows:
            row.setVisible(showing_files and row.parked_file() is not None)
        for i, row in enumerate(self.sug_rows):
            row.setVisible(not showing_files
                           and (self._sug_scroll + i) < len(self._suggestions))
        self.more_action.setVisible(not showing_files and self.can_show_more())
        self.files_action.setVisible(bool(self.shown_files()))
        self.suggestions_action.setVisible(bool(self.shown_files()))
        self.files_action.set_tone(theme.ACCENT_BASE if showing_files
                                   else theme.LINE_CONTROL)
        self.suggestions_action.set_tone(theme.LINE_CONTROL if showing_files
                                         else theme.ACCENT_BASE)
        self.update()

    def can_show_more(self) -> bool:
        """True while the pool still holds titles this list has not shown.

        Asked of the POOL and not of the returned length: a search that found
        exactly ten and one that found sixty both hand back ten, and a *More*
        that returns the same ten is a button that lies.
        """
        return bool(self._suggestions) and self._pool > len(self._suggestions)

    def show_more(self):
        """Ten more of the same ranking — never a re-ranking.

        The pool a `Suggester` builds does not depend on ``want``, so asking
        for twenty returns the same first ten in the same order with ten more
        under them.  If it did depend on ``want``, the row a person was
        reaching for would move as they pressed this.
        """
        shown = len(self._suggestions)
        self._want += theme.UNRES_ROWS
        if self._searching:
            # Whatever is on screen is what gets longer — a typed query is as
            # much "the list" as the file's own reading is.
            self.run_search()
        else:
            self._rebuild_suggestions()
        # Land on the join rather than at the top or the bottom: one row of
        # overlap says "this is where you were" without hunting for it.
        self._sug_scroll = max(0, shown - 1)
        self._show_suggestions()
        self._refresh_footer()

    def _pick_row(self, row):
        """The pick is an index into the LIST, not into the ten slots.

        A slot shows a different suggestion after a scroll, so a pick stored
        as a slot number would quietly become a pick of something else — the
        press after it writes a pin.
        """
        index = self._sug_scroll + self.sug_rows.index(row)
        if index >= len(self._suggestions):
            return
        self._picked = -1 if index == self._picked else index
        for i, r in enumerate(self.sug_rows):
            r.set_selected(self._sug_scroll + i == self._picked)
        self._refresh_footer()

    def picked(self):
        if 0 <= self._picked < len(self._suggestions):
            return self._suggestions[self._picked]
        return None

    def _refresh_footer(self):
        """Which verbs are offered, and what the hexagon calls itself.

        **The decided list offers the same three writes and renames two of
        them.**  It has to be the same three: changing a pin, converting it to
        a dismissal and taking it back are `pin`, `dismiss` and `clear` — the
        methods the waiting list already calls, on a row of the same shape.  A
        second set of verbs would be a second way to write the same two tables.

        What changes is the wording, because the sentence is different.  In
        *waiting* a press answers a question for the first time; in *decided*
        it replaces an answer, and a hexagon that still said `Match` would not
        say that the row already has one.  *Skip* goes: it means "leave this
        undecided and show me the next undecided one", and neither half of that
        exists in a list where everything is decided.
        """
        item = self.current()
        decided = bool(item and item.decision)
        on_record = item.decided_tconst if decided else ""
        self.split_action.setVisible(self.can_split())
        self.season_action.setVisible(
            item is not None and item.item_scope == "folder")
        self.season_action.set_label(self.season_label())
        self._place_season_action()
        chosen = self.picked()
        # A press that would write exactly what is already there is not
        # available.  It is the one press in this window that reads as working
        # and changes nothing — and in the decided list it is also the easiest
        # one to make, because the answer on record sits at the top of the list.
        can_match = (chosen is not None
                     and not (self._mode == LIST_DECIDED
                              and chosen.tconst == on_record))
        self.match_button.setEnabled(can_match)
        # The accent marks the action that is available, exactly as it travels
        # across Manage Data's pipeline row (§11.4).  Here it has one place to
        # be and one condition: a row is chosen.
        self.match_button.set_accent(can_match)
        exposure = item.exposure if item else 0
        verb = "Re-match" if self._mode == LIST_DECIDED else "Match"
        # **The number on the button is what the press will touch, and once
        # files can be unticked that is no longer the same as the group's
        # size.**  A button reading "Match all 22" over a list with eight ticks
        # would be the window describing a press it is not about to make.
        if item is not None and not self.all_ticked() and self.ticked_files():
            self.match_button.set_label("%s %d" % (verb,
                                                   len(self.ticked_files())))
        elif item is not None and exposure > 1:
            self.match_button.set_label("%s all %d" % (verb, exposure))
        else:
            self.match_button.set_label(verb)
        if self._mode == LIST_DECIDED:
            self.dismiss_action.setVisible(
                item is not None and item.decision != "dismissed")
            self.skip_action.setVisible(False)
            self.undo_action.set_label("Undo decision")
            self.undo_action.setVisible(item is not None)
            return
        self.undo_action.set_label("Undo")
        self.dismiss_action.setVisible(item is not None and not decided)
        self.skip_action.setVisible(not decided)
        self.undo_action.setVisible(decided)

    # ================================================================ actions
    def run_search(self):
        """A typed title, through the same ladder.

        Return searches and `Match` commits — Window 6's two verbs and no
        timer, for its reason: the alternative is a query re-run on every
        keystroke over a three-million-row index.
        """
        item = self.current()
        text = self.search.text().strip()
        if item is None or not text:
            return
        if text != self._searching:
            # A different question gets a fresh ten.  Carrying a widened list
            # across a new query would answer it at a length nobody chose.
            self._want = theme.UNRES_ROWS
        engine = self.suggester()
        if not engine.available:
            return
        duration = (item.files[0].duration_s
                    if item.item_scope == "file" and item.files else None)
        self._suggestions = engine.for_query(
            text, kind=self._folder_kind(item), duration_s=duration,
            want=self._want)
        self._pool = engine.last_pool
        self._searching = text
        self._picked = -1
        self._sug_scroll = 0
        self._show_suggestions()
        self._refresh_footer()

    def _subset_items(self, item) -> list:
        """The items a press should write, now that files can be unticked.

        **All ticked writes the GROUP; a subset writes the ticked FILES.**  A
        folder pin covering files a person had just excluded would be the
        window doing the opposite of what it showed, and re-narrowing the
        folder key instead would silently govern files that are not even
        parked.  A file pin says exactly what was ticked and nothing else — and
        it outranks any folder pin, so the two can never fight
        (`HandDecisions.decide`).

        The cost is honest: one row per file rather than one for the folder.
        That is what a subset IS.
        """
        if item is None:
            return []
        if self.all_ticked() or not self.ticked_files():
            return [item]
        return [ParkedItem(item_scope="file", item_key=str(found.file_id),
                           label=found.file_name or found.rel_path,
                           root_id=found.root_id, root_path=item.root_path,
                           top_label=item.top_label, files=[found])
                for found in self.ticked_files()]

    def commit_match(self):
        item, choice = self.current(), self.picked()
        if item is None or choice is None:
            return
        for target in self._subset_items(item):
            # A season is a property of a folder of episodes, so it rides only
            # on the whole-group press.  `pin` drops it on a file scope anyway;
            # saying so here makes the intent visible at the call site too.
            self.decisions.pin(target, choice.tconst,
                               season=self._season if target is item else None)
        self.decisions_changed.emit()
        self._after_decision()

    def commit_dismiss(self):
        item = self.current()
        if item is None:
            return
        for target in self._subset_items(item):
            self.decisions.dismiss(target)
        self.decisions_changed.emit()
        self._after_decision()

    def undo(self):
        item = self.current()
        if item is None:
            return
        self.decisions.clear(item)
        self.decisions_changed.emit()
        if self._mode == LIST_DECIDED:
            # The row was a decision and now is not, so it leaves this list
            # entirely — and its file goes back to being unresolved, which the
            # waiting list will show after the next Match.
            self._reload_keeping_place()
            return
        self.select(self._selected)

    #: The highest season this control will count to before wrapping back to
    #: "the filenames already know".  Pokémon has 25 and is the longest thing
    #: in the library; 40 leaves room without making the wrap unreachable.
    SEASON_CEILING = 40

    def _place_season_action(self):
        """Just left of the search field, on the footer line.

        **Not right-aligned on the footer, which is where it was first put and
        which is wrong**: the search field owns the right-hand 260 px of that
        line, so the control was drawn underneath it and could not be seen at
        all.  Not among the verbs either — it decides nothing, it changes what
        `Match` will write — so it sits in the gap between the two, which is
        the only place on that line that says both things.

        Placed here rather than only in `resizeEvent` because the LABEL changes
        width: `Season —` is not `Season 40`, and a control positioned once at
        construction drifts by however much the widest label added.
        """
        gap = theme.SP_XL
        x = self.search.x() - gap - self.season_action.width()
        self.season_action.move(
            round(x),
            round(self.footer_y()
                  + (theme.SHAPE_ACTION - self.season_action.height()) / 2.0))

    # ------------------------------------------------ the right column's face
    def face(self) -> str:
        return self._face

    def set_face(self, face: str):
        """Switch the right column between the ten suggestions and the files.

        Selecting a row does NOT reset it.  Somebody working through a run of
        folder groups is asking the same question of each, and a face that
        snapped back to Suggestions on every press would make them re-open it
        every time.
        """
        if face == self._face:
            return
        self._face = face
        self._file_scroll = 0
        self._show_suggestions()
        self._refresh_footer()

    def shown_files(self) -> list:
        item = self.current()
        return list(item.files) if item is not None else []

    def _toggle_file(self, row):
        """Tick or untick one file.  The set holds what is OFF."""
        found = row.parked_file()
        if found is None:
            return
        if found.file_id in self._untick:
            self._untick.discard(found.file_id)
        else:
            self._untick.add(found.file_id)
        row.set_ticked(found.file_id not in self._untick)
        self._refresh_footer()
        self.update()

    def ticked_files(self) -> list:
        """The parked files a press would act on."""
        return [f for f in self.shown_files() if f.file_id not in self._untick]

    def all_ticked(self) -> bool:
        files = self.shown_files()
        return bool(files) and len(self.ticked_files()) == len(files)

    # -------------------------------------------------------- what a group IS
    def shape_line(self) -> str:
        """One computed sentence saying what the selected group is.

        **This is the sentence the window was missing.**  `Sailor Moon — 22
        files` is true and useless; *22 files · 7 folders · 9 clips · 8 films ·
        5 specials* is the same group described so that it shows at a glance it
        is not a show, before anything is pressed.

        Counts only, and no verdict.  The window still refuses to decide; it
        has stopped hiding what it already knows.
        """
        item = self.current()
        if item is None or not item.files:
            return ""
        shapes = {}
        for found in item.files:
            key = file_shape(found.file_name or found.rel_path)
            shapes[key] = shapes.get(key, 0) + 1
        folders = {tuple(f.folder_parts) for f in item.files}
        bits = [_plural(len(item.files), "file")]
        if len(folders) > 1:
            bits.append(_plural(len(folders), "folder"))
        for key in ("episode", "clip", "film", "special"):
            if shapes.get(key):
                bits.append("%d %s" % (shapes[key], key if shapes[key] == 1
                                       else key + "s"))
        return " \u00b7 ".join(bits)

    def mixed_shapes(self) -> bool:
        """True when the group is not all one kind of thing.

        A folder of forty episodes and one opening clip is NOT mixed for this
        purpose -- one stray does not make a shelf -- so a shape has to be at
        least a fifth of the group before it counts as a second kind.
        """
        item = self.current()
        if item is None or len(item.files) < 2:
            return False
        shapes = {}
        for found in item.files:
            key = file_shape(found.file_name or found.rel_path)
            shapes[key] = shapes.get(key, 0) + 1
        floor = max(1, len(item.files) // 5)
        return sum(1 for n in shapes.values() if n >= floor) > 1

    def can_split(self) -> bool:
        """A waiting folder group whose files sit in more than one folder."""
        item = self.current()
        if item is None or item.item_scope != "folder":
            return False
        if self._mode == LIST_DECIDED or item.decision:
            return False
        return len({tuple(f.folder_parts) for f in item.files}) > 1

    def split_current(self):
        """Break one folder group into one group per folder its files are in.

        **`MatchDecisions._narrow` only ever collapses downward** -- it moves a
        key to the deepest folder holding every parked file, which is what
        makes `Grimm - Extras` one decision.  It has no way to break a group
        APART, so a folder whose files disagree stays one row and one question:
        `Sailor Moon`, 22 files across 7 folders, with no answer that is true of
        all of them.

        **Splitting is a view, not a write.**  Nothing is pinned, dismissed or
        recorded; reloading the window puts the group back, so a person who
        splits and changes their mind has lost nothing.
        """
        item = self.current()
        if not self.can_split():
            return
        groups = {}
        for found in item.files:
            groups.setdefault(tuple(found.folder_parts), []).append(found)
        made = []
        for parts, files in groups.items():
            rel = "/".join(parts)
            made.append(ParkedItem(
                item_scope="folder", item_key="%s/%s" % (item.root_id, rel),
                label=parts[-1] if parts else item.label,
                root_id=item.root_id, folder_rel=rel,
                top_label=item.top_label or (parts[0] if parts else item.label),
                root_path=item.root_path, files=files))
        made.sort(key=lambda i: (-len(i.files), i.label.lower()))
        at = self.items.index(item)
        self.items[at:at + 1] = made
        self._untick.clear()
        self._sync_rows()
        self.select(min(at, len(self.items) - 1))
        self.resizeEvent(None)
        self.update()

    def cycle_season(self):
        """— → 1 → 2 → … → 40 → —, one press at a time.

        A stepper rather than a typed field because there is exactly one of
        these in the app and a text box would bring a second kind of input
        into a window that has one (the search bar), with a second set of
        validation rules for a number between 1 and 40.
        """
        if self._season is None:
            self._season = 1
        elif self._season >= self.SEASON_CEILING:
            self._season = None
        else:
            self._season += 1
        self._refresh_footer()

    def season_label(self) -> str:
        return ("Season —" if self._season is None
                else "Season %d" % self._season)

    def skip(self):
        self._advance()

    def _after_decision(self):
        if self._mode == LIST_DECIDED:
            # Re-read rather than patch.  `pin` and `dismiss` update the two
            # fields they know about, but `decided_title` and
            # `decision_applied` are answers the LIBRARY gives, and after a
            # re-match both are wrong on the object in hand: the row would go
            # on printing the title just replaced.
            self._reload_keeping_place()
            return
        for row in self.rows:
            row.update()
        self._advance()

    def _reload_keeping_place(self):
        """Re-read the list without throwing away where the person was.

        `reload` sends both the scroll and the selection to the top, which is
        right when the list is first built and wrong after a press: the row
        just decided is somewhere down a list of a hundred, and the next thing
        a person wants to look at is beside it.  The index is clamped rather
        than remembered by key, because a row can legitimately vanish — that is
        what `undo` does to it.
        """
        index, scroll = self._selected, self._scroll
        self.reload()
        if not self.items:
            return
        self._selected = max(0, min(index, len(self.items) - 1))
        self._scroll = max(0, min(scroll,
                                  max(0, len(self.items)
                                      - theme.UNRES_LIST_ROWS)))
        self.select(self._selected)
        self.resizeEvent(None)

    def _advance(self):
        """Move to the next item nobody has decided yet, wrapping once.

        Wrapping rather than stopping at the end: the list is worked through in
        several sittings and the undecided ones are not contiguous.
        """
        if not self.items:
            return
        for step in range(1, len(self.items) + 1):
            index = (self._selected + step) % len(self.items)
            if not self.items[index].decision:
                self.select(index)
                self._reveal(index)
                return
        self.select(self._selected)

    def _reveal(self, index: int):
        if index < self._scroll:
            self._scroll = index
        elif index >= self._scroll + theme.UNRES_LIST_ROWS:
            self._scroll = index - theme.UNRES_LIST_ROWS + 1
        self.resizeEvent(None)

    def wheelEvent(self, event):
        """Two columns, two lists, and the pointer says which.

        The right column only scrolls once *More* has made it longer than its
        ten slots; before that a wheel there does nothing, which is correct —
        there is nothing under the tenth row.
        """
        step = -1 if event.angleDelta().y() > 0 else 1
        if event.position().x() > self.right_x():
            # Whichever face is showing is the one the wheel is over.  A wheel
            # that scrolled the hidden list would be scrolling something the
            # person cannot see, and they would find it moved when they
            # switched back.
            if self._face == FACE_FILES:
                limit = max(0, len(self.shown_files()) - theme.UNRES_ROWS)
                self._file_scroll = max(0, min(limit, self._file_scroll + step))
            else:
                limit = max(0, len(self._suggestions) - theme.UNRES_ROWS)
                self._sug_scroll = max(0, min(limit, self._sug_scroll + step))
            self._show_suggestions()
            return
        limit = max(0, len(self.items) - theme.UNRES_LIST_ROWS)
        self._scroll = max(0, min(limit, self._scroll + step))
        self.resizeEvent(None)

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
                  "Unresolved files", theme.T_SECTION, theme.TEXT_PRIMARY)
        draw_text(p, QRectF(c.left(), theme.SET_PAD, c.width(),
                            theme.SET_TITLE_H),
                  self.header_note(), theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignRight | Qt.AlignVCenter)
        p.fillRect(QRectF(c.left(),
                          theme.SET_PAD + theme.SET_TITLE_H + theme.SP_SM,
                          c.width(), theme.RULE_W), line)

        # No "What is parked" here any more: the two toggle actions ARE the
        # label of this column, and a heading above a control that names the
        # same thing is the label written twice.
        draw_text(p, QRectF(c.left(), self.body_top(), theme.UNRES_LIST_W,
                            theme.T_MICRO.px),
                  self.list_note(), theme.T_MICRO,
                  theme.TEXT_TERTIARY, Qt.AlignRight | Qt.AlignVCenter)
        shown = min(len(self.rows) - self._scroll, theme.UNRES_LIST_ROWS)
        for i in range(1, max(0, shown)):
            p.fillRect(QRectF(c.left(), self.list_top() + i * theme.SET_ROW_H,
                              theme.UNRES_LIST_W, theme.RULE_W), line)
        if not self.items:
            draw_text(p, QRectF(c.left() + theme.SP_M, self.list_top(),
                                theme.UNRES_LIST_W, theme.SET_ROW_H),
                      self.empty_text(), theme.T_BODY, theme.TEXT_TERTIARY,
                      Qt.AlignLeft | Qt.AlignVCenter, elide=True)

        self._paint_evidence(p)

        p.fillRect(QRectF(self.right_x(), self.evidence_rule_y(),
                          theme.UNRES_SUG_W, theme.RULE_W), line)
        # The two face names ARE the label now (`suggestions_action` /
        # `files_action`), so nothing is painted here — but the label still has
        # to say how many, and a toggle cannot carry a count without becoming a
        # sentence.  The count moved to the note on the right.
        note_w = theme.UNRES_SUG_W - (
            self.suggestions_action.width() + theme.SP_L
            + self.files_action.width() + theme.SP_L)
        if self.more_action.isVisible():
            note_w -= self.more_action.width() + theme.SP_L
        draw_text(p, QRectF(self.right_x() + theme.UNRES_SUG_W
                            - max(0, note_w)
                            - (self.more_action.width() + theme.SP_L
                               if self.more_action.isVisible() else 0),
                            self.suggestions_label_y(),
                            max(0, note_w), theme.T_MICRO.px),
                  self.suggestions_note(), theme.T_MICRO, theme.TEXT_TERTIARY,
                  Qt.AlignRight | Qt.AlignVCenter, elide=True)
        # The rules divide whichever face is showing.  Drawn from the visible
        # list's length, or an empty suggestion list would leave the file rows
        # undivided and a short file list would carry ten rules.
        divided = (len(self.shown_files()) if self._face == FACE_FILES
                   else len(self._suggestions))
        for i in range(1, min(divided, theme.UNRES_ROWS)):
            p.fillRect(QRectF(self.right_x(),
                              self.suggestions_top() + i * theme.SET_ROW_H,
                              theme.UNRES_SUG_W, theme.RULE_W), line)
        # "Nothing in the catalogue comes close" is about the SUGGESTIONS.
        # Painted regardless of face it lands on top of the file list, which
        # is the one place in this window a person is reading filenames.
        if self._face != FACE_FILES and (self._note or not self._suggestions):
            draw_text(p, QRectF(self.right_x() + theme.SP_M,
                                self.suggestions_top(), theme.UNRES_SUG_W,
                                theme.SET_ROW_H),
                      self._note or self.nothing_found_text(), theme.T_BODY,
                      theme.TEXT_TERTIARY, Qt.AlignLeft | Qt.AlignVCenter,
                      elide=True)
        p.end()

    # ---------------------------------------------------------------- strings
    def list_note(self) -> str:
        """The figure at the right of the toggle row — what this list holds.

        The decided list counts what a decision *reaches*, not how many rows
        there are, because that is the number that surprises: 106 decisions on
        the live library govern 5,605 files, and 34 folder pins are 5,000 of
        them.  The waiting list keeps saying "decisions" for the opposite
        reason — there the rows are the work.
        """
        if self._mode == LIST_DECIDED:
            if not self.items:
                return ""
            owed = sum(1 for i in self.items if not i.decision_applied)
            base = "%d over %s" % (len(self.items),
                                   _plural(sum(i.exposure for i in self.items),
                                           "file"))
            return base + (" · %d owed" % owed if owed else "")
        return "%d decisions" % len(self.items)

    def header_note(self) -> str:
        if self._mode == LIST_DECIDED:
            pins = sum(1 for i in self.items if i.decision == "pinned")
            dismissals = len(self.items) - pins
            if not self.items:
                return ""
            odd = sum(1 for i in self.items if title_differs(i))
            return "%s · %s · %d unlike the name" % (
                _plural(pins, "match", "matches"),
                _plural(dismissals, "dismissal"), odd)
        files = sum(i.parked_count for i in self.items)
        folders = sum(1 for i in self.items if i.item_scope == "folder")
        if not files:
            return ""
        singles = len(self.items) - folders
        return "%s · %s · %s" % (
            _plural(files, "file"), _plural(folders, "folder"),
            "%d on its own" % singles if singles == 1
            else "%d on their own" % singles)

    def empty_text(self) -> str:
        """A no-work outcome is a sentence with a reason in it — §3's rule.

        "Nothing parked" and "no library yet" look identical as an empty list
        and are opposite states: one is finished, the other has not started.
        """
        if not self.decisions.available():
            return ("No library yet — run Match in Manage Data and anything it "
                    "cannot place will appear here.")
        if self._mode == LIST_DECIDED:
            return ("Nothing decided by hand yet. What you match or dismiss "
                    "under Waiting appears here.")
        return "Nothing is parked. Every probed file found a title."

    def nothing_found_text(self) -> str:
        if self.current() is None:
            return ""
        if self._searching:
            return "Nothing in the catalogue matches “%s”." % self._searching
        return ("Nothing in the catalogue comes close. Search for a title, or "
                "mark it Not a title.")

    def suggestions_label(self) -> str:
        count = len(self._suggestions)
        word = _COUNT_WORD[count] if count < len(_COUNT_WORD) else str(count)
        if self._searching:
            return "%s for “%s”" % (word, self._searching)
        return "%s most likely" % word

    def suggestions_note(self) -> str:
        """What sits at the right of the label row, left of *More*.

        A decided item says so; otherwise the figure says how much of the pool
        is on screen, which is the only way to read a list that scrolls
        inside a block that does not.
        """
        item = self.current()
        if item is None:
            return ""
        if self._face == FACE_FILES:
            # **The shape line lives here, at the top of the list it
            # describes.**  It was going to go in the evidence band with the
            # other facts; it belongs over the files, because it is a summary
            # OF them and a person reads it and then reads down.
            # Short: the full shape line is in the evidence band above, where
            # it has the width for it.  This says how much is under the
            # pointer, which is what a list header is for.
            files = self.shown_files()
            ticked = len(self.ticked_files())
            if ticked != len(files):
                return "%d of %s ticked" % (ticked, _plural(len(files), "file"))
            return _plural(len(files), "file")
        if not self._suggestions:
            return ""
        if self._mode == LIST_DECIDED:
            # The waiting list's wording sent people to Undo because that was
            # the only way out of a decision.  Here it is not: pick another row
            # and press Re-match.  Undo is for wanting no decision at all.
            if not item.decision_applied:
                return "not in the library yet — run Match"
            return ("pick another to change it" if item.decision == "pinned"
                    else "not a title · pick one to change it")
        if item.decision == "pinned":
            return "matched · press Undo to change it"
        if item.decision == "dismissed":
            return "not a title · press Undo to change it"
        shown = len(self._suggestions)
        if shown > theme.UNRES_ROWS:
            first = self._sug_scroll + 1
            return "%d–%d of %d found" % (
                first, min(shown, self._sug_scroll + theme.UNRES_ROWS),
                self._pool)
        return "%d of %d found" % (shown, self._pool)

    # --------------------------------------------------------------- evidence
    def _decided_name(self, item) -> tuple:
        """``(title, year)`` for the decision on this row.

        The library first, because that is what the person will see on the
        shelf; then the row `_lift_current` fetched from the catalogue, which
        is the only name available for a pin the next Match has not applied
        yet.  Falling straight to the id would put a `tt` number on screen for
        the whole window between a re-match and a Match — which is exactly the
        stretch in which a person is checking they did it right.
        """
        if item.decided_title:
            return item.decided_title, item.decided_year
        for found in self._suggestions:
            if found.tconst == item.decided_tconst and found.title:
                return found.title, found.year
        return "", None

    def _decided_evidence(self, item, first):
        """The four evidence lines for a decision, rather than for a refusal.

        The waiting panel's job is *why did Match give up*; this one's is **is
        this answer right**, and they share no line but the path.  The last
        line is the whole point of the window: it puts the name on disk and the
        title chosen for it in one sentence, which is the comparison a person
        opened this list to make.
        """
        if item.item_scope == "folder":
            title = item.label
            tail = " — %s, one decision" % _plural(item.exposure, "file")
            root = _under(item, (item.folder_rel or item.label) + "\\…")
            facts = ["%s beneath it" % _plural(item.exposure, "file")]
            durations = sorted(f.duration_s for f in item.files if f.duration_s)
            if durations:
                facts.append("median " + _minutes(durations[len(durations) // 2]))
        else:
            title, tail = item.label, ""
            root = _under(item, first.rel_path if first else "")
            facts = [_minutes(first.duration_s if first else None)]
            if first and first.resolution_class:
                facts.append(first.resolution_class)
            if first and first.size_bytes:
                facts.append("%.1f GB" % (first.size_bytes / 1073741824))
        facts.append("in the library" if item.decision_applied
                     else "waiting for the next Match")
        named, named_year = self._decided_name(item)
        if item.decision == "dismissed":
            reading = "you said this is not a title — nothing here is matched"
        elif named:
            reading = "you matched this to %s%s" % (
                named, " · %d" % named_year if named_year else "")
        else:
            # A pin whose title the library does not hold AND the catalogue
            # cannot name: the id is all there is to print, and printing it is
            # better than a blank line that looks like a bug.
            reading = "you matched this to %s — not in the catalogue" % (
                item.decided_tconst or "—")
        return title, tail, root, facts, reading

    def _paint_evidence(self, p: QPainter):
        item = self.current()
        x = self.right_x()
        w = theme.UNRES_SUG_W
        y = self.evidence_top()
        if item is None:
            return
        first = item.files[0] if item.files else None
        if self._mode == LIST_DECIDED:
            title, tail, root, facts, reading = self._decided_evidence(item,
                                                                       first)
        elif item.item_scope == "folder":
            title = item.label
            tail = " — %d files, one decision" % item.parked_count
            root = _under(item, (item.folder_rel or item.label) + "\\…")
            durations = sorted(f.duration_s for f in item.files if f.duration_s)
            facts = ["%d parked" % item.parked_count]
            if item.settled_count:
                # The number the button acts on, said before it is pressed.
                facts.append("%d already placed" % item.settled_count)
            if durations:
                facts.append("median " + _minutes(durations[len(durations) // 2]))
            # **The shape line replaces "the folder reads as X" for a folder.**
            # What the folder reads as is already the row's label and the first
            # line of this panel; what the folder CONTAINS was nowhere, and it
            # is the thing that says a 22-file group is not a show.  Full width
            # here, where the note above it elides at 430 px.
            reading = self.shape_line() or (
                "the folder reads as %s — no runtime is compared for a folder"
                % (item.top_label or item.label or "—"))
            if self.mixed_shapes():
                reading += " — more than one kind of thing"
        else:
            title, tail = item.label, ""
            root = _under(item, first.rel_path if first else "")
            facts = [_minutes(first.duration_s if first else None)]
            if first and first.resolution_class:
                facts.append(first.resolution_class)
            if first and first.size_bytes:
                facts.append("%.1f GB" % (first.size_bytes / 1073741824))
            reading = ("the name reads as %s%s — Match's best was %.3f"
                       % (first.guess_title or "—",
                          " · %d" % first.guess_year if first and first.guess_year
                          else "", first.best_score if first else 0.0))
        # Match's reasons belong to the waiting list alone.  A decided file was
        # not refused — it was placed, exactly where it was told to be — and
        # printing "under the bar" beside a decision would be describing the
        # run before the one that made it.
        if self._mode != LIST_DECIDED:
            for reason, count in item.reasons.items():
                facts.append(REASON_TEXT.get(reason, reason)
                             + (" ×%d" % count if count > 1 else ""))

        draw_text(p, QRectF(x, y, w, theme.UNRES_EV_TITLE_H), title + tail,
                  theme.T_TILE_TITLE, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        y += theme.UNRES_EV_TITLE_H + theme.SP_S
        draw_text(p, QRectF(x, y, w, theme.UNRES_EV_PATH_H), root,
                  theme.T_BODY, theme.TEXT_SECONDARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        y += theme.UNRES_EV_PATH_H + theme.SP_S
        draw_text(p, QRectF(x, y, w, theme.PROGRESS_ROW_H), " · ".join(facts),
                  theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        y += theme.PROGRESS_ROW_H + theme.SP_S
        draw_text(p, QRectF(x, y, w, theme.PROGRESS_ROW_H), reading,
                  theme.T_TILE_META, theme.TEXT_TERTIARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
