"""Window 6 — Add screenshot.  One question: *where in this title?*

Opened by the Top 4 slot menu (``LAYOUT.md`` §11.2).  It asks for a timestamp
inside the title's probed length, **cuts the frame**, shows it, and hands both
back.  ``SettingsWindow`` writes the time to the slot's ``MediaRef.still_at_s``;
the picture itself lives in the stills cache (§9.7's folder, §3's file name).

**It used to cut nothing, and that was the whole complaint.**  The window
recorded a number and nothing on screen changed, which is indistinguishable
from a broken button.  The frame is now real, and the machinery that makes it
lives in ``stills.py`` because §9.7's still strip needs the same thing.

**A window and not a panel**, because it was asked for as one, and because
the confirm panel's precedent is a question over the *whole* settings window
— this is a question about one line of it, and the window it opens in stays
usable behind it.

**There is no Window 5.**  §16.1 retired that number with Set Directories and
says not to reuse it, so this is 6.

**The field is the app's fourth text input** and takes the ``AccountNameField``
idiom — a bare ``QLineEdit`` over an underline — at ``T_BODY``.  Like that
field it measures its font rather than trusting the role's leading, which is
the lesson the account name taught (§11.2).

**Return cuts; Add commits.**  Two verbs and no timer.  The alternative — cut
as you type, on a debounce — needs a ``QTimer`` this app does not otherwise
have and re-reads the file on every keystroke; the alternative to *that* is
committing a frame nobody has seen, which is what this window did before.  So
Return means *show me that moment*, ``Add`` is disabled until a frame exists,
and pressing it commits the picture on screen.

**Validation gates the button rather than colouring the field.**  §2 has no
error role, and this is the fifth place to want one; the one state the design
does have for "not yet" is the disabled hexagon Manage Data introduced, so an
unparseable or out-of-range time leaves *Add* disabled and the **status line**
says why.

**The status line is the old limit line, renamed for what it does.**  Its
resting message is the range; it also carries ``Reading frame…``, ``Press
Enter to see the frame``, and the one sentence a failure has to say.  One line
doing four jobs is still one line saying *what you need to know about this
attempt*, which is what it always was — §2 has no error role, and inventing a
red one for a window this small is the worse trade.
"""

from __future__ import annotations

import math

from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QLineEdit, QWidget

from . import stills, theme
from .stills import StillCutter, StillView, format_timestamp, parse_timestamp
from .widgets import HexButton, TextAction, draw_text, font_for

# ``format_timestamp`` and ``parse_timestamp`` now live in ``stills`` — a
# timestamp is a fact about a moment in a file, not about a window, and the
# cutter has to print one in a failure sentence.  They are imported rather than
# re-implemented so there is exactly one definition of each, and re-exported
# here so §5's description still names the module a reader would look in.
__all__ = ["format_timestamp", "parse_timestamp", "TimestampField",
           "AddScreenshotWindow"]


# ================================================================ the field

class TimestampField(QWidget):
    """A ``T_BODY`` line over an underline.  Reports; does not decide."""

    text_changed = Signal(str)
    submitted = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.edit = QLineEdit(self)
        self.edit.setFrame(False)
        self.edit.setFont(font_for(theme.T_BODY))
        self.edit.setTextMargins(0, 0, 0, 0)
        self.edit.setPlaceholderText("h:mm:ss")
        self.edit.setStyleSheet(
            "QLineEdit { background: transparent; border: none; color: %s; }"
            "QLineEdit::placeholder { color: %s; }"
            % (theme.TEXT_PRIMARY, theme.TEXT_TERTIARY))
        self.edit.textChanged.connect(self.text_changed)
        self.edit.returnPressed.connect(self.submitted)
        self.edit.installEventFilter(self)
        # Measured, not T_BODY.px × leading — see AccountNameField.
        self._line_h = QFontMetricsF(self.edit.font()).height()
        self.setFixedHeight(round(self._line_h + theme.SP_HAIR
                                  + theme.UNDERLINE_W))

    def text(self) -> str:
        return self.edit.text()

    @property
    def hot(self) -> bool:
        return self.underMouse() or self.edit.hasFocus()

    def eventFilter(self, obj, event):
        if obj is self.edit and event.type() in (event.Type.FocusIn,
                                                 event.Type.FocusOut):
            self.update()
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
        self.edit.setGeometry(0, 0, self.width(), round(self._line_h))
        super().resizeEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        y = self.height() - theme.UNDERLINE_W
        p.fillRect(QRectF(0, y, self.width(), theme.UNDERLINE_W),
                   QColor(theme.ACCENT_BASE) if self.hot
                   else QColor(*theme.LINE_TRACK_RGBA))
        p.end()


# =============================================================== the window

class AddScreenshotWindow(QWidget):
    """Window 6.  ``set_target`` names the title; two signals answer.

    Carries the **media id** out, not the rank: the slot can move while this
    window is open (the menu behind it still works), and the id is what the
    user was looking at.  ``SettingsWindow`` looks the rank up at commit time.
    """

    #: A frame was cut and accepted — ``media_id``, seconds.
    still_chosen = Signal(str, float)
    #: Back to the wash.  The cached picture is NOT deleted: it is a cache with
    #: its own invalidation (§9.7), and choosing the same moment again should
    #: be instant rather than another second of ffmpeg.
    still_cleared = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle(f"{theme.APP_NAME} — Add screenshot")
        self.setStyleSheet(f"background: {theme.SURFACE_PAGE};")
        self.setFocusPolicy(Qt.StrongFocus)

        self._media_id = ""
        self._title = ""
        self._source = None         # stills.StillSource | None
        self._limit_s = None
        self._had_still = False
        self._preview = None        # StillView of the frame on screen
        self._message = ""          # a failure sentence, or empty

        self.cutter = StillCutter(self)
        self.cutter.started.connect(self._on_cut_started)
        self.cutter.finished.connect(self._on_cut_finished)
        self.cutter.failed.connect(self._on_cut_failed)

        self.field = TimestampField(self)
        self.field.text_changed.connect(self._on_typed)
        self.field.submitted.connect(self.take_frame)
        self.add_button = HexButton("Add", None, theme.CONFIRM_BTN_W,
                                    theme.SHAPE_ACTION, self, accent=True)
        self.cancel_action = TextAction("Cancel", self)
        self.remove_action = TextAction("Remove", self)
        self.add_button.clicked.connect(self._on_add)
        self.cancel_action.clicked.connect(self.close)
        self.remove_action.clicked.connect(self._on_remove)

        # The whole window is one column of fixed parts, so its height is that
        # sum — measured off the field the way the field measures its font.
        pad = theme.SET_PAD
        w = theme.ADD_STILL_W - 2 * pad
        self._title_y = pad
        self._status_y = self._title_y + theme.SET_TITLE_H + theme.SP_S
        self._field_y = self._status_y + theme.T_MICRO.px + theme.SP_L
        self._preview_y = self._field_y + self.field.height() + theme.SP_L
        # 16:9 of the content width, because that is what two thirds of the
        # library is.  A 4:3 or scope frame is letterboxed inside it in
        # STILL_VOID, which is what the triangle would do with it too.
        self._preview_h = round(w * 9.0 / 16.0)
        self._actions_y = self._preview_y + self._preview_h + theme.SP_XL
        height = round(self._actions_y + theme.SHAPE_ACTION + pad)
        self.setFixedSize(theme.ADD_STILL_W, height)

        self.field.setFixedWidth(w)
        self.field.move(pad, round(self._field_y))
        self.add_button.move(pad, round(self._actions_y))
        self.cancel_action.move(
            pad + theme.CONFIRM_BTN_W + theme.SP_XL,
            round(self._actions_y
                  + (theme.SHAPE_ACTION - self.cancel_action.height()) / 2.0))
        # Remove sits on the content's RIGHT edge, apart from the pair.  It is
        # the only destructive thing in the window, and next to Cancel the two
        # would read as a pair of ways to back out.
        self.remove_action.move(
            round(theme.ADD_STILL_W - pad - self.remove_action.width()),
            round(self._actions_y
                  + (theme.SHAPE_ACTION - self.remove_action.height()) / 2.0))
        self.remove_action.setVisible(False)
        self._revalidate()

    # ------------------------------------------------------------- contents
    def set_data_dir(self, data_dir):
        """Where ffmpeg and ``crop.json`` are looked for.

        Plumbed from ``Library.data_dir()`` rather than left to the process
        default, which is the last place the ``--data-dir`` seam was being
        ignored: a portable ffmpeg in a sandbox's ``bin\\`` was found by Probe
        and not by this window, so the same install could probe a library it
        could not photograph.
        """
        self.cutter.set_data_dir(data_dir)

    def set_target(self, media_id: str, title: str, source, existing=None,
                   has_still=None):
        """Which title, what to call it, which copy, and what it already has.

        ``source`` is a ``stills.StillSource`` — **one object, because its
        parts must agree**: the length this window validates against and the
        file the cutter opens have to be the same copy, or a time legal for a
        152-minute cut runs off the end of a 94-minute one.

        ``has_still`` is **the ref's answer, not the file's**, and the two can
        disagree: a slot whose cache folder was deleted still has a
        ``still_at_s``, so the menu offers *Replace* and *Reposition* while
        ``existing`` is ``None``.  Deriving it from ``existing`` hid *Remove* on
        exactly that slot — which was the only way to clear the stale time, so
        a slot claiming a picture and showing a wash had no way out at all.
        """
        self.cutter.cancel()
        self._media_id = str(media_id or "")
        self._title = str(title or "") or self._media_id
        self._source = source
        limit = getattr(source, "duration_s", None) if source is not None else None
        try:
            limit = float(limit) if limit is not None else None
        except (TypeError, ValueError, OverflowError):
            limit = None
        self._limit_s = limit if limit and math.isfinite(limit) and limit > 0 \
            else None
        self._had_still = (existing is not None if has_still is None
                           else bool(has_still))
        self._preview = existing
        self._message = ""
        self.field.edit.setText("")
        self.remove_action.setVisible(self._had_still)
        self._retitle()
        self._revalidate()
        self.update()

    def _retitle(self):
        """``Add`` or ``Replace`` — a slot that already has a picture is not
        being given its first one, and the button should not say it is."""
        self.add_button.set_label("Replace" if self._had_still else "Add")

    def media_id(self) -> str:
        return self._media_id

    def limit_s(self):
        return self._limit_s

    def preview(self):
        """The frame currently on screen, as a ``StillView``, or ``None``."""
        return self._preview

    def has_existing_still(self) -> bool:
        """Did the slot already have a picture when this window opened?

        An explicit predicate rather than ``remove_action.isVisible()``, which
        is **False on a child of a hidden parent** — the trap §9.7's build
        already hit once, where a control laid out from ``isVisible()`` before
        its window was shown ended up drawn on top of a still.  It decides two
        visible things (the button's label, whether Remove is there), so it has
        to be readable without the window being on screen.
        """
        return self._had_still

    def limit_text(self) -> str:
        """The status line's RESTING message.  Kept under its old name because
        that is what it still is when nothing else is happening."""
        if self._source is None:
            return "No copy of this title has been probed"
        if self._limit_s is None:
            return "Length unknown"
        return "Within 0:00 – %s" % format_timestamp(self._limit_s)

    def status_text(self) -> str:
        """What the line actually prints, in order of what the user needs.

        A failure outranks everything — it is the answer to the press they just
        made.  Then "something is happening", then the nudge that a valid time
        still has to be looked at, then the range.
        """
        if self._message:
            return self._message
        if self.cutter.is_running():
            return "Reading frame…"
        # **Nothing to cut from outranks the nudge — 2026-08-25.**  The branch
        # below asks only whether the field parses, and a never-probed title
        # accepts any time: ``seconds()`` range-checks against ``_limit_s``,
        # which is ``None`` here, so every value passes.  So typing ``1:23``
        # replaced the true resting sentence with *Press Enter to see the
        # frame* — while ``take_frame`` returns silently on
        # ``self._source is None``.  A permanent dead end whose only advice was
        # to keep pressing a key that does nothing.  §5 already says what it
        # should do: "It can no longer cut one, **and the status line says that
        # instead**."
        if self._source is None:
            return self.limit_text()
        if self.seconds() is not None and not self._cut_matches_field():
            return "Press Enter to see the frame"
        return self.limit_text()

    def seconds(self):
        """The field parsed and range-checked, or ``None``."""
        value = parse_timestamp(self.field.text())
        if value is None:
            return None
        if self._limit_s is not None and value > self._limit_s:
            return None
        return value

    def _cut_matches_field(self) -> bool:
        """Is the frame on screen the one the field currently names?

        Compared by the still's own file name, which is the timestamp in
        milliseconds — the same derivation ``stills.still_path`` makes, so the
        two cannot drift.  A preview left over from the slot's existing still
        is not a match for a freshly typed time, which is what stops ``Add``
        committing a picture the field no longer describes.
        """
        value = self.seconds()
        if value is None or self._preview is None or self._source is None:
            return False
        if str(self._source.still_at(value)) != str(self._preview.path):
            return False
        # And it has to BE a picture.  A path that names a truncated file
        # matches the field perfectly well; ``Add`` over a preview reading "No
        # frame yet" is exactly the dead-button state this window exists to
        # stop being.  ``readable`` goes through the pixmap cache, so asking on
        # every keystroke costs one dictionary lookup.
        return stills.readable(self._preview.path)

    # ---------------------------------------------------------------- verbs
    def take_frame(self):
        """Return in the field: cut the frame at the typed time and show it."""
        value = self.seconds()
        if value is None or self._source is None:
            return
        if self._cut_matches_field():
            return
        self._message = ""
        self.cutter.cut(self._source, value)
        self._revalidate()
        self.update()

    def _on_typed(self, *_):
        self._message = ""
        self._revalidate()
        self.update()

    def _on_add(self):
        value = self.seconds()
        if value is None or not self._media_id or not self._cut_matches_field():
            return
        self.still_chosen.emit(self._media_id, value)
        self.close()

    def _on_remove(self):
        if not self._media_id or not self._had_still:
            return
        self.still_cleared.emit(self._media_id)
        self.close()

    def _revalidate(self, *_):
        self.add_button.setEnabled(
            self.seconds() is not None and self._cut_matches_field()
            and not self.cutter.is_running())

    # ----------------------------------------------------------- the cutter
    def _on_cut_started(self):
        self._message = ""
        self._revalidate()
        self.update()

    def _on_cut_finished(self, path: str):
        # A fresh cut is always centred at cover fit.  The framing belongs to
        # the moment, and this is a new one — ``set_top_4_still`` clears the
        # stored aim for the same reason.
        self._preview = StillView(path)
        self._message = ""
        self._revalidate()
        self.update()

    def _on_cut_failed(self, message: str):
        self._message = str(message or "")
        self._revalidate()
        self.update()

    # --------------------------------------------------------------- window
    def present(self):
        self.show()
        self.setWindowState(
            self.windowState() & ~Qt.WindowMinimized | Qt.WindowActive)
        self.raise_()
        self.activateWindow()
        self.field.edit.setFocus()

    def closeEvent(self, event):
        # Nobody is waiting for the answer once the window is gone.
        self.cutter.cancel()
        super().closeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            # The first Escape abandons a running cut; the second closes.  One
            # key that both stopped the work and threw the window away would
            # leave no way to abandon a slow read and try another time.
            if self.cutter.is_running():
                self.cutter.cancel()
                self._message = ""
                self._revalidate()
                self.update()
            else:
                self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def preview_rect(self) -> QRectF:
        pad = theme.SET_PAD
        return QRectF(pad, self._preview_y, self.width() - 2 * pad,
                      self._preview_h)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pad = theme.SET_PAD
        w = self.width() - 2 * pad
        # T_TILE_TITLE, not T_SECTION: this line is a film's name, and the
        # section role's caps would print THE GODFATHER — the same reason the
        # suggestion panel overrides its label role.
        draw_text(p, QRectF(pad, self._title_y, w, theme.SET_TITLE_H),
                  self._title, theme.T_TILE_TITLE, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter, elide=True)
        draw_text(p, QRectF(pad, self._status_y, w, theme.T_MICRO.px),
                  self.status_text(), theme.T_MICRO, theme.TEXT_SECONDARY,
                  elide=True)
        self._paint_preview(p)
        p.end()

    def _paint_preview(self, p: QPainter):
        """The whole frame, fitted — not the triangle's crop.

        Fitted and not covered because this box answers *did I get the moment I
        meant*, and a cover fit would hide two fifths of the picture behind a
        crop the user has not framed yet.  The triangle's share is drawn over
        it as a hairline, so what the slot will take is visible without the box
        pretending to be the slot.
        """
        box = self.preview_rect()
        pix = stills.pixmap_for(self._preview.path) if self._preview else None
        p.fillRect(box, QColor(theme.STILL_VOID if pix is not None
                               else theme.SURFACE_CONTROL))
        if pix is None:
            p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
            p.setBrush(Qt.NoBrush)
            p.drawRect(box)
            draw_text(p, box, "No frame yet", theme.T_MICRO,
                      theme.TEXT_TERTIARY, Qt.AlignCenter)
            return

        scale = min(box.width() / pix.width(), box.height() / pix.height())
        dw, dh = pix.width() * scale, pix.height() * scale
        target = QRectF(box.center().x() - dw / 2.0,
                        box.center().y() - dh / 2.0, dw, dh)
        p.drawPixmap(target, pix, QRectF(0, 0, pix.width(), pix.height()))

        # What the triangle will take, at the framing this still currently has.
        # The triangle's box is TOP4_TRI_BASE × TOP4_TRI_H — near square — so on
        # a 16:9 frame this rectangle is about 58 % of the width, which is the
        # number that makes Reposition worth having.
        share_h = dh / max(1e-6, stills.clamp_zoom(self._preview.zoom))
        aspect = theme.TOP4_TRI_BASE / float(theme.TOP4_TRI_H)
        share_w = min(dw, share_h * aspect)
        share_h = min(dh, share_w / aspect)
        cx = target.left() + float(self._preview.focus_x) * dw
        cy = target.top() + float(self._preview.focus_y) * dh
        p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.RULE_W))
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(cx - share_w / 2.0, cy - share_h / 2.0,
                          share_w, share_h))
