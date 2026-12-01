"""Window 11 — Exclude folders.  ``LAYOUT.md`` §11.5.

The root folders band's second door.  A root is the widest thing Scan can be
given, and until this window existed it was also the narrowest: a drive with
one folder of extras, samples or a second household's films in it could be
indexed whole or not at all.  This window lists what is under each root and
lets a folder be shut out.

**What it shows is the disk, not the index.**  The folders come from
``os.scandir`` on the root the moment a row is opened, never from
``local_file`` — a folder that has never been scanned is exactly the one a
person opens this window to shut out before it is, and an index-fed list could
not show it.

**Expanded on demand, one level at a time.**  A film archive holds thousands
of title folders, each with nothing worth excluding inside it; listing every
level at once would read the whole drive to answer a question about its top.
So a row lists its children only when its triangle is pressed, and until then
the triangle is shown on trust — a folder with no subfolders loses it the
first time it is opened and found empty.

**An excluded folder is collapsed and stays collapsed.**  Everything under it
is excluded too (``Root.is_excluded``), so there is nothing beneath it to
decide about, and a list that let a person tick a folder inside a folder that
is already out would be offering a choice that changes nothing.

**The window reports; Manage Data writes** (§11).  A tick emits
``exclusion_toggled``; the window that owns ``config.json`` applies it,
saves it, and calls ``refresh()``.  So this window never holds a state the
file does not, and a save that fails leaves the tick where the file says it
is rather than where the pointer went.
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import theme
from .local_data.config import normalise_rel
from .widgets import FacetButton, diamond, draw_text, text_width, triangle


# ==================================================================== a node

class FolderNode:
    """One folder under a root — or the root itself, at depth 0.

    ``rel`` is the folder's path relative to its root in ``config.json``'s
    spelling (forward slashes, no ends), which is also ``local_file.rel_path``'s.
    ``children`` is ``None`` until the folder has been listed — *unknown* and
    *none* are different facts, and the triangle reads the difference.
    """

    __slots__ = ("root", "rel", "name", "depth", "expanded", "children",
                 "unreadable")

    def __init__(self, root, rel: str, depth: int):
        self.root = root
        self.rel = rel
        self.name = rel.rsplit("/", 1)[-1] if rel else root.root_path
        self.depth = depth
        self.expanded = False
        self.children = None
        self.unreadable = False

    def is_root(self) -> bool:
        return self.depth == 0

    def excluded(self) -> bool:
        """Ticked on its own — not by an ancestor, which is never shown."""
        key = os.path.normcase(self.rel)
        return any(os.path.normcase(e) == key
                   for e in self.root.excluded_subfolders)

    def path(self) -> str:
        return os.path.join(self.root.root_path, *self.rel.split("/")) \
            if self.rel else self.root.root_path

    def can_expand(self) -> bool:
        """A triangle is drawn until the folder is known to be a leaf."""
        if self.excluded():
            return False
        return self.children is None or bool(self.children)

    def list_children(self):
        """Read the folder's subfolders off the disk, once.

        Sorted case-insensitively, because that is the order the user sees in
        every file manager and the order they will look for a name in.
        Symlinks and junctions are listed like any folder — Scan follows
        neither, but excluding one must still be possible.
        """
        if self.children is not None:
            return self.children
        found = []
        try:
            with os.scandir(self.path()) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            found.append(entry.name)
                    except OSError:
                        continue
        except OSError:
            self.unreadable = True
        found.sort(key=str.casefold)
        base = self.rel + "/" if self.rel else ""
        self.children = [FolderNode(self.root, base + name, self.depth + 1)
                         for name in found]
        return self.children


# ===================================================================== a row

class FolderRow(FacetButton):
    """One node of the tree, indented by depth.

    Two things can be pressed on one row — the triangle, which opens the
    folder, and the rest of it, which ticks the folder out — and
    ``QAbstractButton.clicked`` does not say where.  So the row remembers the
    x of the press that produced the click (``press_x``) and the window
    reads it; a keyboard activation leaves it ``None``, which means the tick.
    A root row has no tick, so anywhere on it opens the root.

    The tick is ``SET_MARK``, the app's one spelling of *this one is chosen*
    (§22.12), and here chosen means **shut out**: the accent diamond is the
    folder Scan will not walk, and its name goes ``TEXT_TERTIARY`` with it,
    because a dimmed row is a folder that is out of the picture, and that is
    the fact the window exists to show.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(round(theme.SET_ROW_H))
        self._node = None
        self.press_x = None

    def node(self):
        return self._node

    def set_node(self, node):
        self._node = node
        self.setVisible(node is not None)
        self.setAccessibleName(node.path() if node else "")
        self.update()

    def indent(self) -> float:
        d = self._node.depth if self._node else 0
        return theme.SP_M + d * theme.EXCLUDE_INDENT

    def triangle_right(self) -> float:
        """Where the triangle's zone ends: presses left of it open the folder."""
        return self.indent() + theme.EXCLUDE_TRI_W + theme.SP_M

    def mousePressEvent(self, event):
        self.press_x = event.position().x()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        self.press_x = None
        super().keyPressEvent(event)

    def paint_body(self, p: QPainter):
        node = self._node
        if node is None:
            return
        box = QRectF(0, 0, self.width(), self.height())
        if self.hot:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL_HOVER)))
            p.drawRect(box)

        x = self.indent()
        cy = box.center().y()
        if node.can_expand():
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.TEXT_PRIMARY if self.hot
                                     else theme.TEXT_SECONDARY)))
            p.drawPolygon(triangle(x + theme.EXCLUDE_TRI_W / 2.0, cy,
                                   theme.EXCLUDE_TRI_W, theme.EXCLUDE_TRI_H,
                                   "down" if node.expanded else "right"))
        x = self.triangle_right()

        excluded = node.excluded()
        if not node.is_root():
            mark = theme.SET_MARK
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.ACCENT_BASE) if excluded
                              else QColor(*theme.LINE_CONTROL_RGBA)))
            p.drawPolygon(diamond(QRectF(x, cy - mark / 2.0, mark, mark)))
            x += mark + theme.SP_M

        tail_text = ""
        if node.is_root():
            n = len(node.root.excluded_subfolders)
            if n:
                tail_text = "%d excluded" % n
        elif node.unreadable:
            tail_text = "could not be read"
        tail = (text_width(tail_text, theme.T_MICRO) + theme.SP_L
                if tail_text else 0)
        width = max(0.0, box.width() - x - theme.SP_M - tail)

        if node.is_root():
            colour = theme.TEXT_PRIMARY if self.hot else theme.TEXT_SECONDARY
        elif excluded:
            colour = theme.TEXT_TERTIARY
        else:
            colour = theme.TEXT_PRIMARY if self.hot else theme.TEXT_SECONDARY
        draw_text(p, QRectF(x, box.top(), width, box.height()), node.name,
                  theme.T_BODY, colour, Qt.AlignLeft | Qt.AlignVCenter,
                  elide=True)
        if tail_text:
            draw_text(p, QRectF(box.right() - tail - theme.SP_M, box.top(),
                                tail, box.height()),
                      tail_text, theme.T_MICRO, theme.TEXT_TERTIARY,
                      Qt.AlignRight | Qt.AlignVCenter)
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawRect(box.adjusted(1, 1, -1, -1))


# ================================================================= the window

class ExcludeWindow(QWidget):
    """Window 11.  A ``Qt.Window`` parented to Manage Data, built once."""

    #: A folder was ticked out or back in: ``(root_id, rel, excluded)``.  The
    #: window that owns ``config.json`` applies it and calls ``refresh()``.
    exclusion_toggled = Signal(str, str, bool)

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle(f"{theme.APP_NAME} — Exclude folders")
        self.setFixedSize(theme.EXCLUDE_W, theme.EXCLUDE_H)
        self.setStyleSheet(f"background: {theme.SURFACE_PAGE};")
        self.setFocusPolicy(Qt.StrongFocus)

        self.cfg = None
        self.root_nodes = []
        self._scroll = 0
        self._note = ""

        self.rows = []
        for _ in range(theme.EXCLUDE_ROWS):
            row = FolderRow(self)
            row.clicked.connect(lambda _=False, r=row: self._on_row(r))
            row.hide()
            self.rows.append(row)

    # =============================================================== geometry
    def content_rect(self) -> QRectF:
        pad = theme.SET_PAD
        return QRectF(pad, pad, self.width() - 2 * pad, self.height() - 2 * pad)

    def body_top(self) -> float:
        return theme.SET_PAD + theme.SET_HEADER_H

    def list_top(self) -> float:
        return self.body_top() + theme.T_MICRO.px + theme.SP_SM

    def note_y(self) -> float:
        return self.list_top() + theme.EXCLUDE_ROWS * theme.SET_ROW_H + theme.SP_XL

    def resizeEvent(self, event):
        c = self.content_rect()
        for i, row in enumerate(self.rows):
            row.setFixedWidth(round(c.width()))
            row.move(round(c.left()), round(self.list_top() + i * theme.SET_ROW_H))
        super().resizeEvent(event)

    # ================================================================== state
    def set_config(self, cfg):
        """The roots to list.  Expanded folders stay expanded across a call
        for the same roots — a Remove or an Add in Manage Data must not fold
        the tree a person was halfway down — keyed by ``(root_id, rel)``
        because a repointed root keeps its id and its exclusions both."""
        self.cfg = cfg
        open_keys = {(n.root.root_id, n.rel) for n in self._all_nodes()
                     if n.expanded}
        self.root_nodes = [FolderNode(root, "", 0) for root in cfg.roots]
        for node in self.root_nodes:
            self._reopen(node, open_keys)
        self._scroll = 0
        self._sync()

    def _reopen(self, node, open_keys):
        if (node.root.root_id, node.rel) in open_keys and node.can_expand():
            node.expanded = True
            for child in node.list_children():
                self._reopen(child, open_keys)

    def refresh(self):
        """Config changed underneath — re-read every tick, and fold whatever
        is now excluded, because there is nothing under it to decide."""
        for node in self._all_nodes():
            if node.excluded():
                node.expanded = False
        self._sync()

    def present(self):
        self.show()
        self.raise_()
        self.activateWindow()

    def _all_nodes(self):
        out = []
        stack = list(reversed(self.root_nodes))
        while stack:
            node = stack.pop()
            out.append(node)
            if node.children:
                stack.extend(reversed(node.children))
        return out

    def visible_nodes(self) -> list:
        """The tree flattened: a node, then its children while it is open."""
        out = []

        def walk(node):
            out.append(node)
            if node.expanded and node.children:
                for child in node.children:
                    walk(child)

        for node in self.root_nodes:
            walk(node)
        return out

    def excluded_count(self) -> int:
        return sum(len(r.excluded_subfolders) for r in self.cfg.roots) \
            if self.cfg else 0

    def _sync(self):
        nodes = self.visible_nodes()
        limit = max(0, len(nodes) - theme.EXCLUDE_ROWS)
        self._scroll = max(0, min(limit, self._scroll))
        for i, row in enumerate(self.rows):
            index = self._scroll + i
            row.set_node(nodes[index] if index < len(nodes) else None)
        self.update()

    def shown_count(self) -> int:
        return min(len(self.visible_nodes()) - self._scroll, theme.EXCLUDE_ROWS)

    # ================================================================ actions
    def _on_row(self, row):
        node = row.node()
        if node is None:
            return
        on_triangle = row.press_x is not None and row.press_x < row.triangle_right()
        if node.is_root() or on_triangle:
            self.toggle_expanded(node)
        else:
            self.request_toggle(node)

    def toggle_expanded(self, node):
        if not node.can_expand():
            return
        node.expanded = not node.expanded
        if node.expanded:
            node.list_children()
            self._note = ("%s could not be read" % node.path()
                          if node.unreadable else "")
        self._sync()

    def request_toggle(self, node):
        if node.is_root():
            return
        self.exclusion_toggled.emit(node.root.root_id, normalise_rel(node.rel),
                                    not node.excluded())

    def wheelEvent(self, event):
        step = -1 if event.angleDelta().y() > 0 else 1
        self._scroll += step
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

        draw_text(p, QRectF(c.left(), theme.SET_PAD, c.width(), theme.SET_TITLE_H),
                  "Exclude folders", theme.T_SECTION, theme.TEXT_PRIMARY)
        p.fillRect(QRectF(c.left(), theme.SET_PAD + theme.SET_TITLE_H + theme.SP_SM,
                          c.width(), theme.RULE_W), line)
        draw_text(p, QRectF(c.left(), self.body_top(), c.width(), theme.T_MICRO.px),
                  "Folders under your roots", theme.T_MICRO,
                  theme.TEXT_SECONDARY)

        shown = self.shown_count()
        for i in range(1, max(0, shown)):
            p.fillRect(QRectF(c.left(), self.list_top() + i * theme.SET_ROW_H,
                              c.width(), theme.RULE_W), line)
        if not self.root_nodes:
            draw_text(p, QRectF(c.left() + theme.SP_M, self.list_top(),
                                c.width(), theme.SET_ROW_H),
                      "No root folders yet — Add one in Manage Data first.",
                      theme.T_BODY, theme.TEXT_TERTIARY)

        note = self._note or self.summary()
        draw_text(p, QRectF(c.left(), self.note_y(), c.width(),
                            theme.PROGRESS_ROW_H),
                  note, theme.T_TILE_META, theme.TEXT_TERTIARY)
        p.end()

    def summary(self) -> str:
        n = self.excluded_count()
        if not n:
            return ("Nothing excluded — open a root and tick a folder to keep "
                    "Scan out of it.")
        return "%d folder%s excluded — saved as you tick, Scan applies it next run." \
            % (n, "" if n == 1 else "s")
