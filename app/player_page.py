"""The player page — §18's chrome over the app's one rectangle of video.

Layout summary (coordinates are pixels at the 1440 × 900 artboard, which §13
pinned as the window's floor):

    title band   y 40–100    back diamond, title, episode/meta line
    scrub        y 736–780   ``paint_progress`` at PLAYER_SCRUB_Y, in a
                             HIT_MIN-tall hit band — the band is the control
    transport    y 800–860   play/pause, the two slots, the time readout
    volume       y 808–852   mute · track · readout, always visible
    streams      y 808–852   fullscreen · more · subtitles · audio

**The video surface is the only new rectangle in the app** (§18.1): the §4
argument that spends the family's one exception on the tile thumbnail is this
argument in its strongest form — the tile is a picture of this, and this is
the thing itself.  Every control laid over it stays in the family: diamonds,
a hairline and a triangle for the scrub, ``panel()`` for the flyouts.

**The chrome model is the overlay** (§18.2): controls float on the picture on
two ``SURFACE_DEEP`` scrims rather than sitting in a band beside it.

**How that is achieved changed on 2026-08-31 — §18.11.**  libVLC renders into
a native child window, which the OS composites outside Qt's stacking order.
The arrangement built on 2026-08-24 answered that by letting Qt promote the
chrome to a native sibling too, and it FAILED on the first real Windows run:
``WA_TranslucentBackground`` on a native *child* has no per-pixel alpha to
composite with a sibling HWND, so the chrome was an opaque rectangle over the
film.  There is no arrangement of two sibling HWNDs in which video pixels
reach the scrim.

**So the chrome is not a sibling any more — it is its own top-level window.**
``PlayerChrome`` is a frameless translucent ``Qt.Tool`` owned by the main
window, tracking the page's rectangle in SCREEN coordinates.  Per-pixel alpha
at top level is a composition the window manager performs against everything
already on the desktop, including another window's D3D content; that is the
one thing a native child cannot have.  **The video surface, ``make_native``
and ``set_hwnd`` are deliberately untouched** — the D3D11 vout keeps hardware
decode and HDR, which the ``vmem`` rewrite §18.10 first chose would have cost
on the library's 235 4K films.

**The mouse follows the same split, and both halves are solved.**  While the
chrome is shown the cursor is over the chrome window and Qt delivers every
event natively.  While it is hidden the cursor is over libVLC and Qt sees
nothing — which is exactly and only what ``_poll_cursor`` is for.  That method
is therefore PERMANENT, not the stopgap its old docstring called it.

**The chrome hides with a cut, not a fade.**  §18.8 reserved a
``PLAYER_FADE_MS`` and it is deliberately not here: there is still no
``QPropertyAnimation`` anywhere in ``app/``, the splash's hard cut is the
precedent, and a translucent fade over an OS-composited native child is
exactly the compositing this page cannot promise.  The cursor goes with it,
and the chrome **never hides while paused** — a paused frame with no controls
is indistinguishable from a frozen app.

**This page writes nothing.**  §10.4's rule: it emits, and ``MainWindow`` —
the one owner of the profile — writes ``resume`` on its behalf.  §18.9's "this
page is ``UserProfile.resume``'s writer" is true one level up, through
``playback_position_changed``.  ``UserLog`` is deliberately not coupled:
§17.6 separates the automatic trace from deliberate authorship, and the
player must not write a log entry.

**The page can live in two windows — §18.12.**  Popped out, ``MainWindow``
reparents it into a ``PlayerWindow`` and the home screen stays on the main
window; a play started there plays here.  libVLC cannot be handed a new
window mid-stream, so the move halts the player and re-opens the same entry
at the same second — the episode step's own path, a hiccup and not a
restart.  Everything on this page reads ``self.window()`` at call time and
never caches it, which is what makes the move possible without a second copy
of the fullscreen and geometry code.

**The ``Logged`` control appears when the credits do — §18.16.**  It is
the band's own ``LoggedButton`` on the top scrim's right, hidden until
``end_roll.EndRollWatch`` calls the roll from snapshots this page asks libVLC
for once a second inside the last quarter of the file.  The page still
writes nothing: pressing it emits ``log_requested`` and ``MainWindow`` opens
the log entry panel — as a top-level window over the video, for the chrome's
own reason — and the mark's fill comes back from ``log_changed`` through
``refresh_logged``, never from the press.

Behaviour constants live HERE and not in ``theme.py`` — §1–§8 are pixels at
the artboard, and a seek size is not a pixel (§18.8).
"""

import os
import sys
import tempfile

from PySide6.QtCore import (QEvent, Qt, QPoint, QPointF, QRect, QRectF,
                            QTimer, Signal)
from PySide6.QtGui import (QColor, QCursor, QImage, QLinearGradient,
                           QPainter, QPen, QRegion)
from PySide6.QtWidgets import QApplication, QWidget

from . import playback_timing, theme
from PySide6.QtGui import QFontMetricsF

from .end_roll import (END_ROLL_SAMPLE_S, END_ROLL_SNAP_W, EndRollWatch,
                       luma_plane_from_image)
from .stills import format_timestamp
from .tiles import LoggedButton
from .widgets import (FacetButton, FlyoutMenu, HexButton, IconDiamondButton,
                      diamond, draw_glyph, draw_text, font_for, paint_progress,
                      triangle)
from .window_decoration import (now_and_once_mapped, set_dwm_decoration,
                                strip_overlay_decoration, warn_once)

# ------------------------------------------------------------- behaviour
#: Chrome hides after this much mouse silence — and never while paused.
PLAYER_IDLE_MS = 2500
#: What the two movie slots and the bare arrows seek, in seconds.  Matches
#: none of VLC's four modifier jumps on purpose (§18.7): binding the bare
#: arrows ADDS a shortcut without overriding anything a VLC user learned.
SKIP_SECONDS = 15
#: 0–200, neutral 100.  Above 100 is amplification, not gain, and libVLC will
#: clip it on some outputs — §13 leaves that row open and 200 is allowed to
#: sound bad.
VOL_RANGE = (0, 200)
VOL_NEUTRAL = 100
VOL_STEP = 5
#: Fastest first, 1× in the middle — the neutral value is the centre and not
#: an end, the way 100 sits mid-track (§18.6).  The flyout — since §18.12 a
#: submenu of the More flyout — is the ONLY way to change rate: the ``+``/``−``
#: keys stay unbound so the player can never reach a rate the flyout cannot
#: mark (§18.7).
SPEED_STEPS = (2.0, 1.5, 1.0, 0.5, 0.25)
#: How many transport polls make one end-roll sample — ``END_ROLL_SAMPLE_S``
#: at ``PLAYER_POLL_MS``, derived so the two cannot drift (§18.16).
END_ROLL_POLLS = max(1, int(round(END_ROLL_SAMPLE_S * 1000.0 / 250.0)))
#: Where the one snapshot lands.  The system temp folder and not the data
#: folder: this page is handed no data folder and the file is overwritten
#: every second and deleted at halt — a cache entry with a one-second life
#: is not a cache.  Per process, so two Cinémas cannot read each other's.
END_ROLL_SNAPSHOT_NAME = "cinema_end_roll_%d.png"


def rate_label(rate: float) -> str:
    """``1×``, ``1.5×``, ``0.25×`` — trailing zeros dropped, one spelling for
    the speed rows and for the More flyout's trailing readout."""
    text = ("%.2f" % float(rate)).rstrip("0").rstrip(".")
    return text + "×"


#: The More flyout's rows (§18.12), keyed so a row's job is never read off
#: its label — the label of the second one flips.
MORE_ROW_SPEED = "speed"
MORE_ROW_POP = "popout"
MORE_LABEL_POP_OUT = "Pop out"
MORE_LABEL_POP_IN = "Pop in"
#: §18.18 — the third row.  A switch and not a flipping label: its state is
#: its trailing readout, the way Speed wears its rate.
MORE_ROW_SHARE = "share"
MORE_LABEL_SHARE = "Share screen"
SHARE_READOUT_ON = "On"
SHARE_READOUT_OFF = "Off"
#: How often the scrub and readout follow the player.
PLAYER_POLL_MS = 250
#: How many polls after an entry starts the page keeps trying to apply the
#: remembered audio and subtitle choice (§18.13).  libVLC announces its
#: elementary streams asynchronously after ``play()`` — the subtitle list is
#: ``[Off]`` alone for a beat and grows as the demuxer finds tracks — so a
#: choice that matches nothing on the first poll may match on the fourth.
#: It is equally how long the page HOLDS a choice it has already applied:
#: libVLC picks a stream when it announces it, so a match on poll one can be
#: overridden on poll two, and only holding survives that.
#: Twelve polls is three seconds; a track that has not appeared by then is not
#: in this file, and the page stops asking rather than fighting a choice the
#: user makes by hand.
TRACK_CHOICE_POLLS = 12
#: §18.17 — how long the end of an episode waits before the next one starts
#: on its own.  Ten seconds: long enough to read the title of what is coming
#: and press Esc or LOGGED, short enough that a binge is not a series of
#: waits.  The countdown is printed on the control, so the number is never a
#: surprise.
PLAYER_NEXT_COUNTDOWN_S = 10


class PlaybackRequest:
    """Everything ``MainWindow.play_title`` resolved, in one hand-over.

    ``entries`` is ``Library.play_entries``'s answer — already narrowed to the
    format bubble's ``file_ids`` when a copy was chosen, which is what makes
    the version played the version selected.  ``entry_index`` and
    ``position_s`` are the starting point: the resumed episode and second, or
    the first entry at zero.
    """

    def __init__(self, media_id="", title_text="", media_kind="movie",
                 entries=(), entry_index=0, position_s=0.0, meta_text="",
                 track_choices=None):
        self.media_id = str(media_id)
        self.title_text = str(title_text)
        self.media_kind = str(media_kind or "movie")
        self.entries = tuple(entries)
        self.entry_index = max(0, int(entry_index))
        self.position_s = max(0.0, float(position_s))
        #: The line under the title when the entry has no episode identity —
        #: a film's meta line, the same slot ``ResumeBlock`` calls ``episode``.
        self.meta_text = str(meta_text)
        #: §18.13 — ``{"audio": {"track_id", "track_name"}, "subtitle": {...}}``
        #: from ``UserProfile.track_choice``, either key absent when the
        #: account never chose.  Resolved by ``MainWindow`` like everything
        #: else here: the page reads the profile through nothing but this.
        self.track_choices = dict(track_choices or {})


# ==================================================================== controls

class PlayPauseButton(FacetButton):
    """The ``SHAPE_ENTRY`` 60 diamond in solid accent — §18.3.

    The only solid-accent object on the page, which is §8.2's device for "the
    primary thing to do here" applied to a screen whose primary is obvious.
    A filled control has no fill to lighten, so hover moves its **edge** to
    ``TEXT_ON_ACCENT`` — ``HexButton``'s ``accent=True`` rule, restated here
    because this is a diamond and that is a hexagon.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._playing = False
        self.setFixedSize(theme.SHAPE_ENTRY, theme.SHAPE_ENTRY)
        self.setAccessibleName("Play or pause")

    def set_playing(self, playing: bool):
        """Repainted from the poll, never from its own click — the control
        shows the player's state, not its own last intent."""
        playing = bool(playing)
        if self._playing != playing:
            self._playing = playing
            self.update()

    def is_showing_pause(self) -> bool:
        return self._playing

    def hitButton(self, pos):
        return diamond(QRectF(self.rect())).containsPoint(QPointF(pos),
                                                          Qt.OddEvenFill)

    def paint_body(self, p: QPainter):
        box = QRectF(self.rect())
        inset = self.body_inset()
        p.setPen(QPen(QColor(theme.TEXT_ON_ACCENT if self.hot
                             else theme.ACCENT_BASE), theme.BORDER_W))
        p.setBrush(QColor(theme.ACCENT_BASE))
        p.drawPolygon(diamond(box, inset))
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(diamond(box, inset + theme.BORDER_W + 6))
        name = "pause" if self._playing else "play"
        draw_glyph(p, name, box.center().x(), box.center().y(),
                   theme.SETTINGS_GLYPH, QColor(theme.TEXT_ON_ACCENT))


class SkipDiamondButton(FacetButton):
    """One of the two ``SHAPE_ACTION`` 48 slots — §18.4.

    ``slot_kind`` is decided when the page is BUILT, from the title's kind,
    and never by anything the user does afterwards — a construction branch,
    not the dual-behaviour control §9.1 had to solve for ``SourceToggle``.

    A movie slot carries a ``RAIL_BULLET`` triangle and the numeral **15** —
    a rewind glyph cannot say *fifteen*, and the number is the whole content
    of the control.  A TV slot is previous/next **episode**: the same triangle
    against a terminal bar, the §4 way to say "to the adjacent one".
    """

    def __init__(self, slot_kind: str, direction: str, parent=None):
        super().__init__(parent)
        self._slot_kind = slot_kind          # "skip" | "episode"
        self._dir = direction                # "left" | "right"
        self.setFixedSize(theme.SHAPE_ACTION, theme.SHAPE_ACTION)
        if slot_kind == "skip":
            name = "%s 15 seconds" % ("Back" if direction == "left"
                                      else "Forward")
        else:
            name = "%s episode" % ("Previous" if direction == "left"
                                   else "Next")
        self.setAccessibleName(name)

    def slot_kind(self) -> str:
        return self._slot_kind

    def hitButton(self, pos):
        return diamond(QRectF(self.rect())).containsPoint(QPointF(pos),
                                                          Qt.OddEvenFill)

    def paint_body(self, p: QPainter):
        box = QRectF(self.rect())
        inset = self.body_inset()
        enabled = self.isEnabled()
        p.setPen(QPen(QColor(theme.ACCENT_BASE) if (self.hot and enabled)
                      else QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(QColor(theme.SURFACE_CONTROL_HOVER
                          if (self.hot and enabled)
                          else theme.SURFACE_CONTROL))
        p.drawPolygon(diamond(box, inset))
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(diamond(box, inset + theme.BORDER_W + 3))

        ink = (QColor(theme.TEXT_PRIMARY) if enabled
               else QColor(*theme.LINE_TRACK_RGBA))
        cx, cy = box.center().x(), box.center().y()
        tri_w, tri_h = theme.RAIL_BULLET
        if self._slot_kind == "skip":
            # Triangle, SP_HAIR, numeral — 10 + 3 + ~15 inside the ~34 px a 48
            # diamond's interior offers.  The triangle points the way the seek
            # goes; the numeral says how far.
            group_w = tri_w + theme.SP_HAIR + 15
            left = cx - group_w / 2.0
            p.setPen(Qt.NoPen)
            p.setBrush(ink)
            p.drawPolygon(triangle(left + tri_w / 2.0, cy, tri_w, tri_h,
                                   self._dir))
            draw_text(p, QRectF(left + tri_w + theme.SP_HAIR, cy - 8, 20, 16),
                      "15", theme.T_BUTTON, theme.TEXT_PRIMARY if enabled
                      else theme.TEXT_TERTIARY,
                      Qt.AlignLeft | Qt.AlignVCenter)
        else:
            # Episode: the triangle against a terminal bar — |◀ and ▶| — two
            # marks from the family, no glyph table entry spent.
            bar_x = cx + (-1 if self._dir == "left" else 1) * (tri_w * 0.9)
            p.setPen(Qt.NoPen)
            p.setBrush(ink)
            p.drawPolygon(triangle(cx - (tri_w * 0.1
                                         if self._dir == "left" else
                                         -tri_w * 0.1), cy, tri_w, tri_h,
                                   self._dir))
            p.setPen(QPen(ink, 2.0, Qt.SolidLine, Qt.FlatCap))
            p.drawLine(QPointF(bar_x, cy - tri_h / 2.0),
                       QPointF(bar_x, cy + tri_h / 2.0))


class ScrubBand(QWidget):
    """The seek control: ``HIT_MIN`` tall, painted 2 px tall — §18.3.

    The hit band is the control and the hairline is only what it looks like;
    a 2 px line cannot be grabbed, and this is the one thing on the page that
    will feel broken however good it looks if it is got wrong.  The paint is
    ``widgets.paint_progress`` and not a new painter — §4's whole answer to
    "how does this app show progress", already lifted out of ``ResumeBlock``
    once for Manage Data; a third copy would buy nothing but drift.
    """

    fraction_seeked = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fraction = 0.0
        self._dragging = False
        # **Height only.**  This was ``setFixedSize(CONTENT_W, HIT_MIN)``, and
        # ``setFixedSize`` sets the MAXIMUM as well — so ``_apply_layout``'s
        # ``chrome.width() - 2 * SP_PAGE`` was silently clamped to 1360 and the
        # band it asks for had never once been the band that appeared.  At
        # 1440 the two agree exactly, which is why nothing looked wrong; on a
        # maximised 1920 window the seek band stopped 520 px short of the
        # margin it is drawn to.  The hit height stays pinned, because a 2 px
        # hairline is what this looks like and ``HIT_MIN`` is what it is.
        self.setFixedHeight(theme.HIT_MIN)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("Seek")

    def set_fraction(self, fraction: float):
        fraction = max(0.0, min(1.0, float(fraction)))
        if abs(fraction - self._fraction) > 0.0005:
            self._fraction = fraction
            self.update()

    def fraction(self) -> float:
        return self._fraction

    def _emit_at(self, x: float):
        self.fraction_seeked.emit(max(0.0, min(1.0, x / self.width())))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._dragging = True
            self._emit_at(event.position().x())

    def mouseMoveEvent(self, event):
        if self._dragging:
            self._emit_at(event.position().x())

    def mouseReleaseEvent(self, event):
        self._dragging = False

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        paint_progress(p, 0,
                       theme.PLAYER_SCRUB_Y - theme.PLAYER_SCRUB_HIT_Y,
                       self.width(), self._fraction)


class VolumeTrack(QWidget):
    """The 0–200 hairline, always out, centred on 100 — §18.5.

    **The fill runs out from the neutral tick, not from zero.**  Bar left of
    centre means quieter than the file, bar right means louder — a fill
    anchored at zero says nothing about which side of neutral you are on, and
    neutral is the only interesting point on a 0–200 scale.  Same
    hit-band-over-hairline split as the scrub.
    """

    volume_changed = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._volume = VOL_NEUTRAL
        self._dragging = False
        self.setFixedSize(theme.VOL_TRACK_W, theme.SHAPE_ICON)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("Volume")

    def set_volume(self, volume: int):
        volume = max(VOL_RANGE[0], min(VOL_RANGE[1], int(volume)))
        if volume != self._volume:
            self._volume = volume
            self.update()

    def volume(self) -> int:
        return self._volume

    def fill_span(self) -> tuple:
        """``(x0, x1)`` of the accent fill in track fractions — the smoke
        test's window onto the centre-anchored rule."""
        half = (self._volume - VOL_NEUTRAL) / float(VOL_RANGE[1])
        centre = 0.5
        return (centre + min(0.0, half), centre + max(0.0, half))

    def _emit_at(self, x: float):
        fraction = max(0.0, min(1.0, x / self.width()))
        self.volume_changed.emit(round(fraction * VOL_RANGE[1]))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._dragging = True
            self._emit_at(event.position().x())

    def mouseMoveEvent(self, event):
        if self._dragging:
            self._emit_at(event.position().x())

    def mouseReleaseEvent(self, event):
        self._dragging = False

    def wheelEvent(self, event):
        step = VOL_STEP if event.angleDelta().y() > 0 else -VOL_STEP
        self.volume_changed.emit(self._volume + step)
        event.accept()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        mid_y = self.height() / 2.0
        p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.PROGRESS_W))
        p.drawLine(QPointF(0, mid_y), QPointF(self.width(), mid_y))
        x0, x1 = self.fill_span()
        if x1 > x0:
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.PROGRESS_W))
            p.drawLine(QPointF(x0 * self.width(), mid_y),
                       QPointF(x1 * self.width(), mid_y))
        tick_w, tick_h = theme.PLAYER_TICK
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.TEXT_SECONDARY))
        p.drawRect(QRectF(self.width() / 2.0 - tick_w / 2.0,
                          mid_y - tick_h / 2.0, tick_w, tick_h))


# ================================================================== the page

class VideoSurface(QWidget):
    """The rectangle libVLC renders into.  Native on purpose — see the module
    docstring — and black on purpose: letterbox bars are part of the picture's
    own presentation, not the page's ``SURFACE_PAGE``.

    The native attributes are applied at **embed time**, not construction:
    they are only meaningful once libVLC is about to paint, and the offscreen
    platform the smoke test runs on warns on every native child it is asked
    to create for nothing.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._made_native = False
        self.setStyleSheet("background: #000000;")
        self.setAutoFillBackground(True)
        self.setFocusPolicy(Qt.NoFocus)

    def make_native(self):
        """Called once, just before ``set_hwnd`` — see the class docstring."""
        if self._made_native:
            return
        self._made_native = True
        self.setAttribute(Qt.WA_DontCreateNativeAncestors, True)
        self.setAttribute(Qt.WA_NativeWindow, True)
        # VLC handles its own painting; Qt must not clear the frame under it.
        self.setAttribute(Qt.WA_PaintOnScreen, True)


class PlayerChrome(QWidget):
    """Every control, on the two scrims, in one **top-level** overlay — §18.11.

    Still one widget rather than per-control windows, so there is exactly one
    thing to stack over the video and one place the scrims are painted.  What
    changed on 2026-08-31 is that it is no longer a *sibling* of the video: it
    is a frameless translucent window of its own.  ``WA_TranslucentBackground``
    means nothing on a native child, which has no per-pixel alpha to blend with
    a sibling HWND; at top level the window manager blends it against whatever
    is already on the desktop, including libVLC's D3D content.  That difference
    is the entire fix.

    ``page`` is passed as the parent so this stays a ``QObject`` child (it dies
    with the page, and ``PlayerPage.eventFilter`` can still recognise its
    controls) while ``Qt.Tool`` makes it a window OWNED by the main window —
    always above that owner, following its minimise and restore, and never in
    the taskbar.

    **``WindowDoesNotAcceptFocus`` is load-bearing, not decoration.**  §18.7's
    keymap is a handler on ``PlayerPage``; it only keeps working while the MAIN
    window stays active.  Without this flag a click on the chrome activates the
    chrome window instead and every key in the band dies.  If the keys ever go,
    suspect this first.

    Ordinary children inside it still composite into its own backing store, so
    every control and both flyouts are unchanged.
    """

    def __init__(self, page: "PlayerPage"):
        # The flags go in the constructor rather than through setWindowFlag:
        # changing them afterwards destroys and recreates the native window.
        super().__init__(page,
                         Qt.Tool
                         | Qt.FramelessWindowHint
                         | Qt.NoDropShadowWindowHint
                         | Qt.WindowDoesNotAcceptFocus)
        self._page = page
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        #: The last ``_strip_window_decoration`` result — ``None`` until the
        #: first show.  The evidence a real-screen hairline is debugged from.
        self.decoration_report = None
        #: The region last given to ``setMask`` — see ``apply_mask``.
        self._mask_rects = None
        self._mask_pending = False

    # ------------------------------------------------------------ the mask
    # **2026-12-06, the tearing.**  This window is a per-pixel-alpha layered
    # window the size of the whole page.  While it is up, Windows' compositor
    # has to blend EVERY video frame under it and cannot hand the film to the
    # screen directly, and each repaint pushed the whole page-sized bitmap
    # through ``UpdateLayeredWindow`` on the GUI thread.  On a 4K HDR film that
    # is the tearing Ian saw and the mouse lag with it — the one thing VLC.exe,
    # whose controls are not layered over the picture, never does.
    #
    # So the window is cut down to what it actually draws: the two scrims,
    # every visible control and open flyout, and nothing in between.  The
    # picture in the middle is no longer under a layered window at all.  The
    # unplayable notice is drawn mid-page, so that state keeps the full rect.
    def mask_rects(self):
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0 or self._page._notice:
            return None
        rects = [QRect(0, 0, w, min(h, theme.PLAYER_SCRIM_T)),
                 QRect(0, max(0, h - theme.PLAYER_SCRIM_B), w,
                       min(h, theme.PLAYER_SCRIM_B))]
        for child in self.children():
            if (isinstance(child, QWidget) and not child.isWindow()
                    and not child.isHidden()):
                rects.append(child.geometry())
        return [(r.x(), r.y(), r.width(), r.height()) for r in rects]

    def apply_mask(self):
        self._mask_pending = False
        rects = self.mask_rects()
        if rects == self._mask_rects:
            return
        self._mask_rects = rects
        if rects is None:
            self.clearMask()
            return
        region = QRegion()
        for r in rects:
            region = region.united(QRegion(QRect(*r)))
        self.setMask(region)

    def schedule_mask(self):
        """Coalesced: a flyout opening moves and shows several widgets in
        one turn, and one ``SetWindowRgn`` for all of them is enough."""
        if not self._mask_pending:
            self._mask_pending = True
            QTimer.singleShot(0, self.apply_mask)

    def childEvent(self, event):
        if event.type() == QEvent.ChildAdded and event.child().isWidgetType():
            event.child().installEventFilter(self)
        super().childEvent(event)

    def eventFilter(self, obj, event):
        if (event.type() in (QEvent.Show, QEvent.Hide, QEvent.Move,
                             QEvent.Resize)
                and obj.parent() is self):
            self.schedule_mask()
        return False

    def resizeEvent(self, event):
        self.schedule_mask()
        super().resizeEvent(event)

    def showEvent(self, event):
        # Re-applied on EVERY show, not just the first: the attributes are held
        # per HWND, and an HWND Qt ever recreates would quietly get its
        # decoration back.
        now_and_once_mapped(self._strip_window_decoration)
        super().showEvent(event)

    def _strip_window_decoration(self):
        """Tell Windows this is not a window — §18.11, 2026-08-31.

        Both of ``window_decoration``'s sources are cleared here, where the
        main window in fullscreen takes only the DWM one: this window's style
        word is nobody else's, and ``WS_THICKFRAME`` costs it nothing — it is
        positioned by ``sync_chrome_geometry`` and must never be resized by
        hand.  Still non-fatal, still reported: see that module.
        """
        self.decoration_report = strip_overlay_decoration(int(self.winId()))
        warn_once("window decoration not fully stripped",
                  self.decoration_report)
        return self.decoration_report

    def paintEvent(self, event):
        # Cheap when nothing moved: ``apply_mask`` returns on an equal region.
        # Catches a state change no child event announces (the notice).
        self.schedule_mask()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        deep = QColor(theme.SURFACE_DEEP)

        top = QLinearGradient(0, 0, 0, theme.PLAYER_SCRIM_T)
        deep.setAlphaF(theme.PLAYER_SCRIM_A)
        top.setColorAt(0.0, QColor(deep))
        deep.setAlphaF(0.0)
        top.setColorAt(1.0, QColor(deep))
        p.fillRect(QRectF(0, 0, self.width(), theme.PLAYER_SCRIM_T), top)

        bottom = QLinearGradient(0, self.height() - theme.PLAYER_SCRIM_B,
                                 0, self.height())
        deep.setAlphaF(0.0)
        bottom.setColorAt(0.0, QColor(deep))
        deep.setAlphaF(theme.PLAYER_SCRIM_A)
        bottom.setColorAt(1.0, QColor(deep))
        p.fillRect(QRectF(0, self.height() - theme.PLAYER_SCRIM_B,
                          self.width(), theme.PLAYER_SCRIM_B), bottom)

        self._page.paint_chrome_text(p, self.width(), self.height())

    def mouseMoveEvent(self, event):
        self._page.note_activity()
        super().mouseMoveEvent(event)

    def mouseDoubleClickEvent(self, event):
        """§18.14 — a double-click on the picture toggles fullscreen.

        It lands HERE and not on ``VideoSurface`` because libVLC's own child
        HWND takes every mouse event over the video (the finding behind
        ``_poll_cursor``); the chrome is the only surface of this page's that
        the pointer can actually reach, and it covers the page exactly.  A
        double-click on a control never arrives — children take their own
        presses — so this cannot fire from the scrub or a diamond.  Left
        button only, the same button the fullscreen diamond answers to.
        """
        if event.button() == Qt.LeftButton:
            self._page.note_activity()
            self._page.toggle_fullscreen()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class PlayerWindow(QWidget):
    """The pop-out's window — §18.12.  A bare ``Qt.Window`` with NO parent,
    so it is independent: its own taskbar entry, free to sit behind the home
    screen or on another monitor.  (``SettingsWindow`` is the other kind, a
    window owned by the main one; a film you want to keep watching while you
    browse must not be pinned above what you are browsing.)

    It holds exactly one child, the ``PlayerPage`` ``MainWindow`` reparents
    into it, and gives it the whole rectangle.  The title-bar X is not a
    close: it is reported to ``MainWindow``, which stops playback and pops
    the page back in — the window itself is only ever hidden, so its
    geometry survives to the next pop-out.
    """

    #: The title-bar X (or Alt+F4).  ``MainWindow`` answers by closing the
    #: player and popping in; the event itself is ignored.
    close_requested = Signal()

    def __init__(self):
        super().__init__(None, Qt.Window)
        self.setWindowTitle("Cinéma")
        self.setStyleSheet("background: #000000;")
        # The page hangs its band from its own edges (§18.3), so a window
        # smaller than the artboard still shows a complete transport.  This
        # floor is what keeps the band's two ends from crossing.
        self.setMinimumSize(theme.PLAYER_WINDOW_MIN_W,
                            theme.PLAYER_WINDOW_MIN_H)
        self._page = None

    def set_page(self, page):
        self._page = page
        if page is not None:
            page.setGeometry(0, 0, self.width(), self.height())

    def page(self):
        return self._page

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._page is not None:
            self._page.setGeometry(0, 0, self.width(), self.height())

    def closeEvent(self, event):
        event.ignore()
        self.close_requested.emit()


class PlayerPage(QWidget):
    """§18.  Owns the libVLC ``MediaPlayer``, the chrome, and the keymap.

    The page emits and ``MainWindow`` writes — see the module docstring.  The
    keymap binds **only what is visible in the band** (§18.7): a shortcut with
    no on-screen twin is one nobody discovers and everybody maintains.
    """

    #: Esc, or the back diamond: leave for the page the play came from.
    #: ``MainWindow`` decides where that is — the page never navigates itself.
    back_requested = Signal()
    #: (media_id, file_id, position_s) — on pause, on halt, and at the poll's
    #: coarse cadence while paused-then-sought.  ``MainWindow`` writes
    #: ``UserProfile.set_resume`` with exactly these three.
    playback_position_changed = Signal(str, int, float)
    #: (media_id, file_id) — the file played to its end.  ``MainWindow``
    #: clears the resume point; the title stays in Recently Watched, which is
    #: what "finished" already means there (§8).
    playback_finished = Signal(str, int)
    #: The More flyout's Pop out / Pop in row.  The page does not move
    #: itself: ``MainWindow`` owns both windows and the stack (§18.12).
    pop_toggle_requested = Signal()
    #: (media_id, which, track_id, track_name) — the user picked an audio or
    #: subtitle track, by row or by the ``B``/``V`` cycle.  ``MainWindow``
    #: writes ``UserProfile.set_track_choice`` (§18.13).  Never emitted for a
    #: choice the page applied on its own from the request.
    track_chosen = Signal(str, str, int, str)
    #: (media_id) — the ``Logged`` control in the chrome was pressed (§18.16).
    #: ``MainWindow.open_log_entry`` answers, over the video; the page never
    #: opens anything and never reads the log — the fill it shows comes from
    #: ``set_logged_for`` and ``refresh_logged``, the rows' own seam.
    log_requested = Signal(str)
    #: (media_id, file_id) — one ENTRY reached its end, whether or not the
    #: player is about to close (§18.17).  ``MainWindow`` moves the resume
    #: point on (or clears it); ``playback_finished`` above is now only the
    #: "and close" half, emitted when there is nothing left to offer here.
    entry_finished = Signal(str, int)
    #: (wanted) — the More flyout's Share screen row (§18.18).  The page asks
    #: for the state it does not have; ``MainWindow`` owns the libVLC
    #: instance and is the one thing that can swap it under the film, so it
    #: answers with ``set_screen_share`` once the new engine is up.
    share_toggle_requested = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("background: #000000;")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)

        self._vlc_instance = None
        self._player = None
        self._request = None
        self._entry_index = 0
        self._muted = False
        self._volume = VOL_NEUTRAL
        self._rate = 1.0
        #: Whether this page is living in the ``PlayerWindow`` — set by
        #: ``MainWindow`` through ``set_popped_out``; read by the More row's
        #: label and nothing else here.
        self._popped_out = False
        #: §18.18 — what the Share screen row reads.  ``MainWindow``'s word,
        #: like ``_popped_out``: the page never decides it.
        self._screen_share = False
        self._was_fullscreen = False
        #: The last ``_decorate_main_window`` result — ``None`` until the
        #: first fullscreen.  The chrome's ``decoration_report``, for the
        #: other HWND.
        self.main_window_decoration_report = None
        self._duration_s = 0.0
        self._position_s = 0.0
        self._finished = False       # this entry reached its end: no position
        self._stale = False          # the handle stopped answering: no position
        self._notice = ""            # the unplayable state's one sentence
        #: What the chrome last showed from the poll — ``_on_poll`` repaints
        #: only when this changes.
        self._chrome_drawn = None
        #: §18.13 — which of the request's track choices this entry is still
        #: holding against the player, and how many polls are left to hold
        #: them.  Emptied by the budget running out or by the user choosing
        #: by hand — **never by a match**; see ``_apply_track_choices``.
        self._track_choices_pending = set()
        self._track_choice_polls_left = 0
        #: §18.17 — the entry has ended and the NEXT EPISODE control is up
        #: with a clock on it; how many seconds it has left (``-1``: no clock).
        self._end_state = False
        self._countdown_s = -1
        #: §18.16 — the end roll.  One watch, ``reset`` per entry; the
        #: callables are ``MainWindow``'s seams for the two things the page
        #: may not read for itself: whether the title is logged, and the
        #: file's stored picture rectangle.
        self.end_roll = EndRollWatch()
        self._logged_for = None
        self._picture_rect_for = None
        self._end_roll_polls = 0
        self._snapshot_requested = False
        self._snapshot_path = os.path.join(
            tempfile.gettempdir(), END_ROLL_SNAPSHOT_NAME % os.getpid())
        #: While a surface of ``MainWindow``'s is open over this page (the log
        #: entry panel), the chrome stays down: ``show_chrome`` and both
        #: revival paths are no-ops until ``hold_chrome(False)``.
        self._chrome_held = False

        self.video_surface = VideoSurface(self)
        self.chrome = PlayerChrome(self)

        # --- NEXT EPISODE (§18.17) -----------------------------------------
        # Built once, hidden until the end roll is called or the entry ends;
        # it sits beside the Logged control (§18.16), which is what "appears
        # at the same time" means.  An accent hexagon, because it is the one
        # thing to do next; the clock it wears at the true end is its label.
        self.next_button = HexButton("Next episode", None,
                                     theme.PLAYER_END_NEXT_W,
                                     theme.SHAPE_ACTION, self.chrome,
                                     accent=True)
        self.next_button.setAccessibleName("Next episode")
        self.next_button.clicked.connect(self.advance_to_next)
        self.next_button.hide()
        self._countdown = QTimer(self)
        self._countdown.setInterval(1000)
        self._countdown.timeout.connect(self._on_countdown_tick)

        # --- title band --------------------------------------------------
        self.back_button = IconDiamondButton("left", self.chrome,
                                             size=theme.SHAPE_ENTRY)
        self.back_button.setAccessibleName("Back")
        self.back_button.clicked.connect(self.back_requested)
        # §18.16 — the band's own control, on the top scrim's right, hidden
        # until the roll is called.  The same class and not a look-alike, so
        # that a person who learned it in the band recognises it here.
        self.logged_button = LoggedButton("Logged", self.chrome)
        self.logged_button.clicked.connect(self._on_logged_clicked)
        self.logged_button.hide()

        # --- transport ---------------------------------------------------
        self.play_button = PlayPauseButton(self.chrome)
        self.play_button.clicked.connect(self.toggle_pause)
        # Built once per open, because kind is a construction branch (§18.4).
        self.slot_left = None
        self.slot_right = None

        # --- scrub -------------------------------------------------------
        self.scrub = ScrubBand(self.chrome)
        self.scrub.fraction_seeked.connect(self.seek_fraction)

        # --- volume ------------------------------------------------------
        self.mute_button = IconDiamondButton("left", self.chrome,
                                             glyph_name="volume")
        self.mute_button.setAccessibleName("Mute")
        self.mute_button.clicked.connect(self.toggle_mute)
        self.volume_track = VolumeTrack(self.chrome)
        self.volume_track.volume_changed.connect(self.set_volume)

        # --- streams, right to left from the content edge ----------------
        self.fullscreen_button = IconDiamondButton(
            "left", self.chrome, glyph_name="fullscreen")
        self.fullscreen_button.clicked.connect(self.toggle_fullscreen)
        self.more_button = IconDiamondButton(
            "left", self.chrome, glyph_name="more")
        self.more_button.setAccessibleName("More")
        self.more_button.clicked.connect(self._toggle_more_menu)
        self.subtitle_button = IconDiamondButton(
            "left", self.chrome, glyph_name="subtitle")
        self.subtitle_button.setAccessibleName("Subtitles")
        self.subtitle_button.clicked.connect(self._toggle_subtitle_menu)
        self.audio_button = IconDiamondButton(
            "left", self.chrome, glyph_name="audio")
        self.audio_button.setAccessibleName("Audio track")
        self.audio_button.clicked.connect(self._toggle_audio_menu)

        # The three flyouts, all opening UPWARD — the first callers to do so;
        # ``FlyoutMenu`` never cared which way, only where it is moved to.
        # The More flyout cascades (§18.12): Speed opens the rate panel
        # BESIDE it, on hover or click, the way Explore's Filter does — and
        # to the LEFT, because More sits one diamond from the right edge and
        # there is no room on the right.
        self.more_menu = FlyoutMenu([], theme.PLAYER_MENU_W_MORE, self.chrome)
        self._refresh_more_rows()
        self.more_menu.row_hovered.connect(self._on_more_hovered)
        self.more_menu.row_clicked.connect(self._on_more_row)
        self.more_menu.entered.connect(self._cancel_submenu_close)
        self.speed_menu = FlyoutMenu(
            [("%s" % r, rate_label(r)) for r in SPEED_STEPS],
            theme.PLAYER_MENU_W_SPEED, self.chrome)
        self.speed_menu.set_markable(True)
        self.speed_menu.row_clicked.connect(self._on_speed_row)
        self.speed_menu.entered.connect(self._cancel_submenu_close)
        self.speed_menu.row_hovered.connect(
            lambda key: self._cancel_submenu_close() if key else
            self._schedule_submenu_close())
        # Explore's reason exactly: the diagonal path from the Speed row to
        # its panel leaves the More panel for a frame, and without the delay
        # the panel closes under the pointer.
        self._sub_timer = QTimer(self)
        self._sub_timer.setSingleShot(True)
        self._sub_timer.setInterval(theme.MENU_HOVER_MS)
        self._sub_timer.timeout.connect(self._close_submenu)
        self.audio_menu = FlyoutMenu([], theme.MENU_W_HIDE, self.chrome)
        self.audio_menu.set_markable(True)
        self.audio_menu.row_clicked.connect(self._on_audio_row)
        self.subtitle_menu = FlyoutMenu([], theme.MENU_W_HIDE, self.chrome)
        self.subtitle_menu.set_markable(True)
        self.subtitle_menu.row_clicked.connect(self._on_subtitle_row)

        # --- timers ------------------------------------------------------
        self._poll = QTimer(self)
        self._poll.setInterval(PLAYER_POLL_MS)
        self._poll.timeout.connect(self._on_poll)
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.setInterval(PLAYER_IDLE_MS)
        self._idle.timeout.connect(self._on_idle)
        #: Where the cursor was at the last poll, in SCREEN coordinates —
        #: ``_poll_cursor``'s only state.  ``None`` means "not read yet",
        #: which is not the same as "at the origin".
        self._last_cursor_pos = None
        #: The ``QWindow`` whose ``screenChanged`` this page is listening to
        #: — connected lazily on show, because ``windowHandle()`` is None
        #: until the window exists, and re-pointed by ``rehome`` when the page
        #: changes windows (§18.12).  The handle and not a bool, so a page
        #: that moved can tell it is listening to the wrong window.
        self._screen_handle = None

        self._apply_layout()

    # ------------------------------------------------------------- plumbing
    def set_vlc(self, vlc_instance):
        """The boot's ``AppContext.vlc_instance`` — §18.9 finally gives it a
        consumer.  ``None`` is the unplayable state, not an error here."""
        self._vlc_instance = vlc_instance

    def is_ended(self) -> bool:
        """The entry has ended and NEXT EPISODE wears its clock (§18.17)."""
        return self._end_state

    def countdown_s(self) -> int:
        """Seconds until the next episode starts on its own, or ``-1``."""
        return self._countdown_s if self._end_state else -1

    def media_id(self) -> str:
        return self._request.media_id if self._request else ""

    def current_entry(self):
        if not self._request or not self._request.entries:
            return None
        try:
            return self._request.entries[self._entry_index]
        except IndexError:
            return None

    def next_entry(self):
        """The entry after the current one, or ``None`` at the end of the
        list — what §18.15 asks when an episode finishes."""
        if not self._request or not self._request.entries:
            return None
        index = self._entry_index + 1
        if 0 <= index < len(self._request.entries):
            return self._request.entries[index]
        return None

    def media_kind(self) -> str:
        return self._request.media_kind if self._request else "movie"

    def is_open(self) -> bool:
        return self._request is not None

    def is_live(self) -> bool:
        """A libVLC player exists — playing, paused or ended.  ``is_open`` is
        true from the first open until the app closes; this is true only
        between ``_start_entry`` and ``_halt_player``, and it is what §11.9
        asks before rebuilding the instance under the page."""
        return self._player is not None

    # ------------------------------------------------------------- open/halt
    def open_playback(self, request: PlaybackRequest):
        """Load one title and start playing.  Any previous playback is halted
        first — its position was already emitted by whoever navigated away."""
        self._halt_player()
        self._request = request
        self._entry_index = min(request.entry_index,
                                max(0, len(request.entries) - 1))
        self._notice = ""
        self._rate = 1.0
        # Cleared here as well as in ``_start_entry``, because neither
        # unplayable branch below reaches it — and a page still flagged
        # finished (or stale) would swallow the next title's position too.
        self._finished = False
        self._stale = False
        self._refresh_more_rows()
        self._build_slots(request.media_kind)
        entry = self.current_entry()
        # A new title starts with the control down and the watch idle;
        # ``_start_entry`` arms both when there is something to play.
        self._arm_end_roll(None)
        self.refresh_logged()
        # No file outranks no libVLC: it is the truer sentence when both hold,
        # and the one the user can act on per-title.
        if entry is None:
            self._notice = "No playable file behind this title"
        elif self._vlc_instance is None:
            self._notice = "libVLC not detected — nothing can play"
        else:
            self._start_entry(self._entry_index, request.position_s)
        self.show_chrome()
        self.chrome.update()

    def halt(self):
        """Stop and emit the final position — the navigate-away path.  Called
        by ``MainWindow`` before it swaps pages, so the write happens while
        the player still knows where it was."""
        self._emit_position()
        self._halt_player()
        # ``hideEvent`` covers the page swap, but ``halt`` is also called on the
        # way out of the app, where nothing hides the page first (§18.11).
        self._dismiss_chrome()
        if self.window().isFullScreen() or self._was_fullscreen:
            self._leave_fullscreen()

    # ------------------------------------------------------ pop out / pop in
    def suspend_for_rehome(self) -> float:
        """The first half of a window move (§18.12): the position is emitted
        — and so written — the player is released, the chrome hidden, and
        fullscreen left, because a fullscreen belongs to the window it was
        entered from.  The request survives; ``resume_after_rehome`` re-opens
        it.  Returns the second to re-open at."""
        position_s = self._position_s
        self._emit_position()
        if self.window().isFullScreen() or self._was_fullscreen:
            self._leave_fullscreen()
        self._halt_player()
        self._dismiss_chrome()
        return position_s

    def rehome(self):
        """The second half, after ``MainWindow`` has reparented this page.

        **The chrome's native window is destroyed and recreated here, on
        purpose.**  It is a ``Qt.Tool`` OWNED by the window it was created
        under — always above it, following its minimise — and Qt sets that
        owner from ``parent().window()`` at creation.  Reparenting the page
        does not touch the chrome's parent object, so the owner would stay
        the old window, and the transport would sit under the new one.
        ``setParent`` with flags is the documented way to force a new native
        window (the class docstring on ``PlayerChrome``), so it is done twice:
        away and back.  ``showEvent`` re-strips the decoration and re-hooks
        the screen on the next show, as it does for any show.
        """
        flags = self.chrome.windowFlags()
        self.chrome.setParent(None, flags)
        self.chrome.setParent(self, flags)
        self._hook_screen()

    def suspend_for_engine(self) -> float:
        """The first half of an ENGINE swap (§18.18): the position is emitted
        — and so written — and the player released.  Nothing else moves:
        the chrome stays up, the window stays put and fullscreen stays
        entered, because unlike a rehome nothing but the libVLC instance is
        changing.  ``MainWindow`` swaps the instance in between and
        ``resume_after_rehome`` is the second half for both.  Returns the
        second to re-open at."""
        position_s = self._position_s
        self._emit_position()
        self._halt_player()
        return position_s

    def resume_after_rehome(self, position_s: float):
        """Re-open the surviving request where it was — after a rehome
        (§18.12) or an engine swap (§18.18).  A page in the unplayable
        state keeps its sentence; there is nothing to re-open."""
        if self._request is None or self._notice:
            self.show_chrome()
            self.chrome.update()
            return
        self._start_entry(self._entry_index, position_s)
        self.show_chrome()
        self.chrome.update()

    # ------------------------------------------------------- the arrow keys
    def showEvent(self, event):
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        # A top-level chrome does NOT follow its parent's visibility (§18.11),
        # so arriving at the page has to place it and show it explicitly.
        self._hook_screen()
        self.show_chrome()
        super().showEvent(event)

    def _hook_screen(self):
        handle = self.window().windowHandle()
        if handle is None or handle is self._screen_handle:
            return
        if self._screen_handle is not None:
            try:
                self._screen_handle.screenChanged.disconnect(
                    self._on_screen_changed)
            except (RuntimeError, TypeError):
                pass
        handle.screenChanged.connect(self._on_screen_changed)
        self._screen_handle = handle

    def hideEvent(self, event):
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        # **And leaving the page has to hide it, or a translucent window full
        # of transport controls floats over the home page.**  This is the one
        # bug a top-level chrome makes possible that a child never could.
        self._dismiss_chrome()
        super().hideEvent(event)

    def mouseDoubleClickEvent(self, event):
        """The page's own copy of the chrome's gesture (§18.14), for the two
        cases where the pointer reaches the page and not the chrome: the
        unplayable state, where no libVLC child exists to take the event, and
        the idle cut, where the chrome is hidden until the cursor moves."""
        if event.button() == Qt.LeftButton:
            self.note_activity()
            self.toggle_fullscreen()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _dismiss_chrome(self):
        """The leaving path — flyouts closed, window hidden.  Not the idle
        cut (``_on_idle``), which also takes the cursor with it."""
        self.close_menus()
        self.chrome.hide()

    def _on_screen_changed(self, _screen):
        self.sync_chrome_geometry()

    def _owns_widget(self, widget) -> bool:
        """Whether ``widget`` is one of this page's — in the page or in the
        chrome window.

        **``isAncestorOf`` alone stopped being enough on 2026-08-31.**  Qt's
        implementation returns False the moment it walks up onto a window, and
        §18.11 made the chrome a window — so every control in the band became
        invisible to ``eventFilter`` and the arrow keys would have died again,
        the same regression that filter exists to fix.  The chrome is therefore
        named explicitly.  Nothing about this is visible in a diff of the
        chrome's own class, which is why it is written down here.
        """
        return (self.isAncestorOf(widget)
                or widget is self.chrome
                or self.chrome.isAncestorOf(widget))

    def eventFilter(self, obj, event):
        """The four arrows belong to the page, not to whichever diamond has
        focus.

        ``FacetButton`` sets ``Qt.StrongFocus`` so a control can be reached by
        Tab and can draw its focus ring — and ``QAbstractButton::keyPressEvent``
        **consumes** the arrows for focus navigation rather than ignoring them.
        So one mouse click on the play diamond and ``←``/``→``/``↑``/``↓``
        stopped working for the rest of the session: no seek, no volume, and
        not even ``note_activity``, so the chrome faded out while the user was
        pressing keys at it.  Every other key in §18.7 survives because
        ``QAbstractButton`` ignores it and it bubbles up to the page.

        Filtered on the **application** and narrowed to this page's widgets
        (``_owns_widget``), rather than installed on each control, because
        ``_build_slots`` replaces two of them on every title — a per-widget
        filter would have to be re-installed in exactly the place most likely
        to be forgotten.  Installed only while the page is shown, so it costs
        nothing elsewhere.

        It also carries the geometry contract: a window MOVE resizes nothing,
        so the page hears about it in no other way (§18.11).
        """
        if (event.type() in (QEvent.Type.Move, QEvent.Type.Resize)
                and obj is self.window()
                and not self.chrome.isHidden()):
            self.sync_chrome_geometry()
            # Deliberately falls through: this is an observer, not a handler,
            # and swallowing a window Move would be a spectacular way to break
            # every other widget in the app.
        if (event.type() == QEvent.Type.KeyPress
                and self.isVisible()
                and event.key() in (Qt.Key_Left, Qt.Key_Right,
                                    Qt.Key_Up, Qt.Key_Down)
                and isinstance(obj, QWidget)
                and self._owns_widget(obj)):
            self.keyPressEvent(event)
            return True
        return super().eventFilter(obj, event)

    def _halt_player(self):
        self._poll.stop()
        self._leave_end_state()
        if self._player is not None:
            try:
                self._player.stop()
                self._player.release()
            except Exception:
                pass
            self._player = None
        # Hand back the 1 ms timer and power-throttling opt-out the film held
        # (``playback_timing``): the tray app must not keep them when idle.
        playback_timing.release()
        self.play_button.set_playing(False)
        self._discard_snapshot()

    # -------------------------------------------------------------- playback
    def _start_entry(self, index: int, position_s: float):
        """Open ``entries[index]`` at ``position_s``.  One method for first
        play and for episode moves, so the two cannot diverge."""
        entry = None
        if self._request and 0 <= index < len(self._request.entries):
            entry = self._request.entries[index]
        if entry is None or self._vlc_instance is None:
            return
        self._entry_index = index
        # An episode move out of one that ended is a fresh entry, and this is
        # the one method both it and first play go through (see the docstring).
        self._finished = False
        self._stale = False
        self._halt_player()
        try:
            self._player = self._vlc_instance.media_player_new()
            media = self._vlc_instance.media_new(entry.media_path)
            if position_s > 0:
                # ``start-time`` on the media, not ``set_time`` after play:
                # it is honoured before the first frame, so a resume does not
                # flash the opening titles first.
                media.add_option(":start-time=%.3f" % float(position_s))
            self._player.set_media(media)
            # The chrome owns every gesture.  VLC's own mouse/key handling is
            # switched off so the native child never swallows the keymap —
            # §18.7's page handler depends on this.
            try:
                self._player.video_set_mouse_input(False)
                self._player.video_set_key_input(False)
            except Exception:
                pass
            self._embed()
            # Even frame pacing — see ``playback_timing`` for why Cinéma tore
            # where VLC itself did not (2026-12-02).
            playback_timing.acquire()
            self._player.play()
            self._apply_volume()
            if self._rate != 1.0:
                self._player.set_rate(self._rate)
            self._duration_s = float(entry.duration_s or 0.0)
            self._position_s = float(position_s)
            # Arm the end-roll watch for THIS entry (§18.16): an episode step
            # is a new file with its own tail, and the control goes down
            # with the old one.
            self._arm_end_roll(entry)
            # Arm the remembered tracks for THIS entry (§18.13).  Per entry
            # and not per open, because an episode step is a new media with
            # its own stream list, and the whole feature is that the choice
            # follows the user across that step.
            self._track_choices_pending = {
                which for which in self._request.track_choices
                if which in ("audio", "subtitle")}
            self._track_choice_polls_left = (
                TRACK_CHOICE_POLLS if self._track_choices_pending else 0)
            # Seed the cursor BEFORE the first tick, or the poll reads
            # ``None`` → a position, calls that a movement, and revives chrome
            # nobody asked for on the first quarter-second of every film.
            self._last_cursor_pos = QCursor.pos()
            self._poll.start()
            self.play_button.set_playing(True)
        except Exception as exc:                     # pragma: no cover
            self._notice = "Playback failed: %s" % exc
            self._halt_player()
        self.chrome.update()

    def _embed(self):
        """Hand libVLC the native window — §3's ``set_hwnd`` on Windows, the
        platform's own call elsewhere, so a dev run on another OS still
        plays."""
        self.video_surface.make_native()
        wid = int(self.video_surface.winId())
        if sys.platform.startswith("win"):
            self._player.set_hwnd(wid)
        elif sys.platform == "darwin":               # pragma: no cover
            self._player.set_nsobject(wid)
        else:
            self._player.set_xwindow(wid)

    def toggle_pause(self):
        if self._player is None:
            return
        self._player.pause()
        # ``pause()`` toggles; the poll follows the real state, but the pause
        # WRITE cannot wait for a poll — §10.1 says on pause, and a crash in
        # the next 250 ms should not eat the position.
        QTimer.singleShot(50, self._after_pause_toggle)

    def _after_pause_toggle(self):
        playing = False
        if self._player is not None:
            try:
                playing = bool(self._player.is_playing())
            except Exception:
                playing = False
        self.play_button.set_playing(playing)
        if not playing:
            self._emit_position()
            self.show_chrome()       # and never hide it again while paused

    def seek_fraction(self, fraction: float):
        if self._player is None or self._duration_s <= 0:
            return
        self._seek_to(fraction * self._duration_s)

    def seek_relative(self, delta_s: float):
        if self._player is None:
            return
        self._seek_to(self._position_s + delta_s)

    def _seek_to(self, position_s: float):
        position_s = max(0.0, min(self._duration_s or 0.0, position_s))
        try:
            self._player.set_time(int(position_s * 1000))
        except Exception:
            return
        self._position_s = position_s
        self.scrub.set_fraction(position_s / self._duration_s
                                if self._duration_s > 0 else 0.0)
        self.chrome.update()

    def step_episode(self, step: int):
        """TV's two slots.  A movie page never builds them, so this cannot
        fire there — the construction branch doing its job."""
        if not self._request:
            return
        index = self._entry_index + step
        if 0 <= index < len(self._request.entries):
            self._emit_position()
            self._start_entry(index, 0.0)

    def set_volume(self, volume: int):
        self._volume = max(VOL_RANGE[0], min(VOL_RANGE[1], int(volume)))
        self.volume_track.set_volume(self._volume)
        self._apply_volume()
        self.note_activity()
        self.chrome.update()

    def _apply_volume(self):
        if self._player is None:
            return
        try:
            self._player.audio_set_volume(0 if self._muted else self._volume)
        except Exception:
            pass

    def toggle_mute(self):
        self._muted = not self._muted
        self.mute_button.set_glyph_name("mute" if self._muted else "volume")
        self._apply_volume()
        self.chrome.update()

    def is_muted(self) -> bool:
        return self._muted

    def set_rate(self, rate: float):
        """Only ``SPEED_STEPS`` values arrive here — the flyout is the only
        caller, which is the invariant §18.7 dropped the ``+``/``−`` keys to
        keep."""
        self._rate = float(rate)
        self._refresh_more_rows()
        if self._player is not None:
            try:
                self._player.set_rate(self._rate)
            except Exception:
                pass

    # ------------------------------------------------------------ fullscreen
    def toggle_fullscreen(self):
        window = self.window()
        if window.isFullScreen():
            self._leave_fullscreen()
            return
        self._was_fullscreen = True
        window.showFullScreen()
        # The chrome's two-beat rhythm: once now, once after Qt has finished
        # restyling the window for fullscreen.
        now_and_once_mapped(self._sync_main_window_decoration)

    def _leave_fullscreen(self):
        self._was_fullscreen = False
        window = self.window()
        if window.isFullScreen():
            window.showNormal()
        self._decorate_main_window(stripped=False)

    def _sync_main_window_decoration(self):
        """Stripped exactly while fullscreen.  The state is read at call time
        rather than captured, because the deferred beat can land after a
        leave in the same turn and must not re-strip a window that has
        already gone back to the desktop."""
        self._decorate_main_window(stripped=self.window().isFullScreen())

    def _decorate_main_window(self, stripped: bool):
        """Strip — or give back — the MAIN window's DWM border and corners.

        Qt's ``showFullScreen`` restyles the window to a borderless popup, and
        Windows 11 rounds and borders that popup as it would a dialog — so the
        film sat inside a white rounded frame whether or not the chrome was
        up, and the chrome's own fix (§18.11) could not reach it because it is
        a different HWND.  Found on the real screen, 2026-09-02.

        Windowed, the decoration is deliberately LEFT ALONE: there it is the
        ordinary frame of an ordinary window, and an app whose window alone
        has square corners on a Windows 11 desktop looks broken, not designed.
        So the way out RESTORES (``stripped=False``) rather than merely not
        stripping — see ``set_dwm_decoration`` for why.  The DWM half only:
        the main window's style word is Qt's across
        ``showFullScreen``/``showNormal`` and is not edited underneath it.
        """
        report = set_dwm_decoration(int(self.window().winId()), stripped)
        self.main_window_decoration_report = report
        warn_once("fullscreen decoration not fully stripped", report)
        return report

    # ----------------------------------------------------------- track menus
    def _tracks(self, which: str):
        """``(key, label)`` rows for audio or subtitles, from the player.

        Track ids arrive as ints and leave as the row keys FlyoutMenu wants —
        strings.  ``-1`` is VLC's own "disabled", relabelled ``Off`` for the
        subtitles menu because that is what it means there.
        """
        if self._player is None:
            return []
        try:
            if which == "audio":
                raw = self._player.audio_get_track_description() or []
            else:
                raw = self._player.video_get_spu_description() or []
        except Exception:
            return []
        rows = []
        for track_id, name in raw:
            if isinstance(name, bytes):
                name = name.decode("utf-8", "replace")
            if track_id == -1:
                name = "Off"
            rows.append((str(track_id), str(name)))
        return rows

    def _current_track(self, which: str) -> str:
        if self._player is None:
            return ""
        try:
            current = (self._player.audio_get_track() if which == "audio"
                       else self._player.video_get_spu())
        except Exception:
            return ""
        return str(current)

    def cycle_track(self, which: str):
        """``B`` and ``V`` — VLC's own keys for the same two cycles."""
        rows = self._tracks(which)
        if not rows:
            return
        keys = [key for key, _ in rows]
        current = self._current_track(which)
        try:
            index = (keys.index(current) + 1) % len(keys)
        except ValueError:
            index = 0
        self._set_track(which, keys[index])

    def _set_track(self, which: str, key: str, remember: bool = True):
        """Select a track.  ``remember`` is the user's hand on it — a row or
        the ``B``/``V`` cycle — and emits ``track_chosen`` so the profile
        keeps it (§18.13); the page applying a remembered choice passes
        ``False`` and writes nothing.  Either way a hand-made choice ends the
        page's own attempts for this entry, so the profile's answer can never
        land on top of the user's a poll later.
        """
        if self._player is None:
            return
        try:
            track_id = int(key)
            if which == "audio":
                self._player.audio_set_track(track_id)
            else:
                self._player.video_set_spu(track_id)
        except Exception:
            return
        if remember:
            self._track_choices_pending.discard(which)
            track_name = ""
            for row_key, row_name in self._tracks(which):
                if row_key == key:
                    track_name = row_name
                    break
            if self._request is not None:
                # The request's own copy moves with the profile's.  Without
                # this the choice reached the profile but not the NEXT
                # entry: an episode step re-arms from ``track_choices``, so
                # turning the subtitles off on episode 3 was undone the
                # moment episode 4 opened and armed last time's answer (or
                # nothing at all, on a title never chosen for before).
                # §18.13's "the choice made on episode 3 is for episode 4"
                # was the doc's, not the code's, until 2026-09-06.
                self._request.track_choices[which] = {
                    "track_id": track_id, "track_name": track_name}
                self.track_chosen.emit(self._request.media_id, which,
                                       track_id, track_name)
        self.chrome.update()

    # -------------------------------------------------------------- flyouts
    def _open_menu_above(self, menu: FlyoutMenu, opener):
        """The house rule turned upward: ``SP_SM`` ABOVE the opener, because
        the transport band sits on the page's bottom margin and below is off
        the screen (§18.6)."""
        if menu.isVisible():
            self.close_menus()
            return
        self.close_menus()
        menu.move(min(opener.x(), self.chrome.width() - menu.width()),
                  opener.y() - theme.SP_SM - menu.height())
        menu.show()
        menu.raise_()

    def _menus(self):
        return (self.more_menu, self.speed_menu, self.audio_menu,
                self.subtitle_menu)

    def close_menus(self):
        self._cancel_submenu_close()
        for menu in self._menus():
            menu.hide()

    def any_menu_open(self) -> bool:
        return any(m.isVisible() for m in self._menus())

    # ------------------------------------------------ the More flyout, §18.12
    def _more_rows(self):
        """``(rows, trailing)`` for the More flyout: Speed carrying the
        current rate as its trailing readout — the state the old speed
        diamond wore on its face (§18.6), kept visible one level down — and
        the pop row, whose label is the *next* state, the way a play diamond
        shows pause."""
        rows = [(MORE_ROW_SPEED, "Speed"),
                (MORE_ROW_POP, MORE_LABEL_POP_IN if self._popped_out
                 else MORE_LABEL_POP_OUT),
                (MORE_ROW_SHARE, MORE_LABEL_SHARE)]
        return rows, [rate_label(self._rate), "",
                      SHARE_READOUT_ON if self._screen_share
                      else SHARE_READOUT_OFF]

    def _refresh_more_rows(self):
        rows, trailing = self._more_rows()
        self.more_menu.set_rows(rows, has_submenu=(MORE_ROW_SPEED,),
                                trailing=trailing)

    def set_popped_out(self, popped_out: bool):
        """``MainWindow``'s word on which window this page is in.  Only the
        row label reads it; the geometry code reads ``self.window()``."""
        self._popped_out = bool(popped_out)
        self._refresh_more_rows()

    def is_popped_out(self) -> bool:
        return self._popped_out

    def set_screen_share(self, on: bool):
        """``MainWindow``'s word on which engine is under the film (§18.18).
        Only the row's readout reads it."""
        self._screen_share = bool(on)
        self._refresh_more_rows()

    def is_screen_share(self) -> bool:
        return self._screen_share

    def _toggle_more_menu(self):
        self._refresh_more_rows()
        self._open_menu_above(self.more_menu, self.more_button)

    def _open_speed_submenu(self):
        """Beside the More panel, to its LEFT, bottoms aligned: both panels
        grow upward from the band, so the taller one reaches higher and the
        Speed row's own y is always inside the panel it opens."""
        self.speed_menu.set_marks({"%s" % self._rate})
        self.speed_menu.move(
            self.more_menu.x() - self.speed_menu.width(),
            self.more_menu.y() + self.more_menu.height()
            - self.speed_menu.height())
        self.speed_menu.show()
        self.speed_menu.raise_()

    def _on_more_hovered(self, key: str):
        if not self.more_menu.isVisible():
            return
        if key == MORE_ROW_SPEED:
            self._cancel_submenu_close()
            if not self.speed_menu.isVisible():
                self._open_speed_submenu()
            return
        # Another row, or no row: the panel goes after the hover delay.
        self._schedule_submenu_close()

    def _on_more_row(self, key: str):
        if key == MORE_ROW_SPEED:
            # Click does what hover does — a cascade that only answers hover
            # is unreachable from a trackpad, Explore's own reason.
            self._on_more_hovered(key)
        elif key == MORE_ROW_POP:
            self.close_menus()
            self.pop_toggle_requested.emit()
        elif key == MORE_ROW_SHARE:
            self.close_menus()
            self.share_toggle_requested.emit(not self._screen_share)

    def _schedule_submenu_close(self):
        if self.speed_menu.isVisible():
            self._sub_timer.start()

    def _cancel_submenu_close(self):
        self._sub_timer.stop()

    def _close_submenu(self):
        self.speed_menu.hide()

    def _toggle_audio_menu(self):
        self._toggle_track_menu(self.audio_menu, self.audio_button, "audio")

    def _toggle_subtitle_menu(self):
        self._toggle_track_menu(self.subtitle_menu, self.subtitle_button,
                                "subtitle")

    def _toggle_track_menu(self, menu, opener, which: str):
        """Both track flyouts, §18.19: the rows, the mark, and a height.

        The panel is capped at ``PLAYER_TRACK_ROWS`` BEFORE it is placed,
        because `_open_menu_above` positions by the panel's height and a cap
        applied afterwards would leave the panel floating above the band.
        The chosen row is then scrolled into view: on a thirty-stream disc the
        current subtitle is what the person opened the menu to see.
        """
        menu.set_rows(self._tracks(which))
        current = self._current_track(which)
        menu.set_marks({current})
        menu.set_max_height(FlyoutMenu.height_for(theme.PLAYER_TRACK_ROWS))
        menu.scroll_to_key(current)
        self._open_menu_above(menu, opener)

    def _on_speed_row(self, key: str):
        try:
            self.set_rate(float(key))
        except ValueError:
            pass
        self.close_menus()

    def _on_audio_row(self, key: str):
        self._set_track("audio", key)
        self.close_menus()

    def _on_subtitle_row(self, key: str):
        self._set_track("subtitle", key)
        self.close_menus()

    # ------------------------------------------------------------- the slots
    def _build_slots(self, media_kind: str):
        """§18.4's construction branch: the page plays one title, and a title
        is one kind, so the slots are decided here and never again."""
        for slot in (self.slot_left, self.slot_right):
            if slot is not None:
                slot.deleteLater()
        slot_kind = "episode" if media_kind == "tv" else "skip"
        self.slot_left = SkipDiamondButton(slot_kind, "left", self.chrome)
        self.slot_right = SkipDiamondButton(slot_kind, "right", self.chrome)
        if slot_kind == "skip":
            self.slot_left.clicked.connect(
                lambda: self.seek_relative(-SKIP_SECONDS))
            self.slot_right.clicked.connect(
                lambda: self.seek_relative(SKIP_SECONDS))
        else:
            self.slot_left.clicked.connect(lambda: self.step_episode(-1))
            self.slot_right.clicked.connect(lambda: self.step_episode(1))
        self._place_slots()
        self.slot_left.show()
        self.slot_right.show()

    # -------------------------------------------------------------- the poll
    def _on_poll(self):
        # First, and outside every guard below: chrome revival is not a fact
        # about libVLC, and a poll that returns early for a player reason must
        # not also stop watching the mouse.
        self._poll_cursor()
        if self._player is None:
            return
        try:
            state = self._player.get_state()
            time_ms = self._player.get_time()
            length_ms = self._player.get_length()
        except Exception as exc:                      # pragma: no cover
            # **A handle that stopped answering must not go on being believed.**
            # Returning alone left ``_position_s`` at whatever the last good
            # poll saw, the transport still drawn and still moving nothing —
            # and then ``_emit_position`` wrote that stale number to the profile
            # on the next pause or navigate-away. An hour of watching would
            # resume where the poll died. Stopping the timer and saying so once
            # is the honest version: the picture may still be on screen, but
            # this page has stopped claiming to know where it is.
            self._poll.stop()
            self._stale = True
            self._notice = "Lost contact with the player (%s)" % exc
            self.show_chrome()
            self.chrome.update()
            return
        import vlc as _vlc
        if state == _vlc.State.Ended:
            self._on_ended()
            return
        if length_ms and length_ms > 0:
            self._duration_s = length_ms / 1000.0
        if time_ms is not None and time_ms >= 0:
            self._position_s = time_ms / 1000.0
        if self._track_choices_pending:
            self._apply_track_choices()
        self.scrub.set_fraction(self._position_s / self._duration_s
                                if self._duration_s > 0 else 0.0)
        playing = bool(self._player.is_playing())
        self.play_button.set_playing(playing)
        self._end_roll_tick(playing)
        # Repaint only when the drawn text can have changed — the readout
        # moves once a second, not four times — and never while hidden: each
        # repaint of a layered window is a bitmap upload (2026-12-06).
        drawn = (int(self._position_s), int(self._duration_s), playing,
                 self._notice)
        if not self.chrome.isHidden() and drawn != self._chrome_drawn:
            self._chrome_drawn = drawn
            self.chrome.update()

    def _apply_track_choices(self):
        """One poll's attempt at §18.13: for each choice still pending, find
        the track in the live stream list and select it.

        **By name first, by id second.**  Two episodes of one encode carry the
        same ``Track 2 - [Japanese]`` under the same id, so either would do;
        a different encode of the next episode can renumber its streams and
        keep the names, and the name is what the user actually chose.  The id
        is the fallback for a stream libVLC never named.  A choice that
        matches neither stays pending until the budget runs out — see
        ``TRACK_CHOICE_POLLS`` for why it is not decided on the first look.

        **A match does not end the attempts; only the budget does.**  libVLC
        selects a stream at the moment its demuxer announces it, which is
        *after* the first polls — and a remembered *Off* matches the
        placeholder ``Off`` row that stands alone for exactly that beat.  A
        page that stopped at its first match therefore set ``-1`` against a
        list with nothing in it, and the track the file flags default came up
        on top a poll later: the subtitles the user turned off, back on, every
        single open.  So each poll in the budget re-asserts the choice, and
        only a *difference* is written to the player.  The user's own hand
        ends it early — ``_set_track`` discards the kind it just chose.
        """
        for which in tuple(self._track_choices_pending):
            choice = self._request.track_choices.get(which) or {}
            rows = self._tracks(which)
            if not rows:
                continue
            wanted_name = str(choice.get("track_name") or "")
            wanted_key = str(choice.get("track_id"))
            key = None
            if wanted_name:
                for row_key, row_name in rows:
                    if row_name == wanted_name:
                        key = row_key
                        break
            if key is None and any(row_key == wanted_key for row_key, _ in rows):
                key = wanted_key
            if key is None:
                continue
            if key != self._current_track(which):
                self._set_track(which, key, remember=False)
        self._track_choice_polls_left -= 1
        if self._track_choice_polls_left <= 0:
            self._track_choices_pending.clear()

    # ------------------------------------------------------ §18.16 end roll
    def set_logged_for(self, fn) -> None:
        """``MainWindow``'s answer to *is this title logged* — a callable of
        ``media_id``, the rows' ``set_logged_for`` shape, so the page reads
        the log through nothing but this."""
        self._logged_for = fn
        self.refresh_logged()

    def refresh_logged(self) -> None:
        """Repaint the control's fill from the log — on open, and from
        ``log_changed`` through ``MainWindow``.  Never from its own press."""
        media_id = self.media_id()
        on = False
        if self._logged_for is not None and media_id:
            try:
                on = bool(self._logged_for(media_id))
            except Exception:
                on = False
        self.logged_button.set_on(on)

    def set_picture_rect_for(self, fn) -> None:
        """``MainWindow``'s answer to *what is this file's picture rectangle*
        — a callable of ``(file_id, probe_signature)`` returning
        ``(x, y, w, h)`` in source pixels or ``None``; ``stills``'
        ``crop.json`` behind it, which this page has no data folder to
        find.  Without it the watch grows the rectangle from the frames."""
        self._picture_rect_for = fn

    def end_roll_shown(self) -> bool:
        """Whether the roll has been called for the entry playing."""
        return not self.logged_button.isHidden()

    def _arm_end_roll(self, entry) -> None:
        """Start the watch over for ``entry`` (``None``: nothing to watch)
        and take the control down — the only way it ever goes down."""
        self._discard_snapshot()
        self._end_roll_polls = 0
        self.logged_button.hide()
        self._leave_end_state()                  # §18.17 — NEXT goes with it
        if entry is None:
            self.end_roll.reset(0.0)
            return
        rect = None
        if self._picture_rect_for is not None:
            try:
                rect = self._picture_rect_for(
                    entry.file_id, getattr(entry, "probe_signature", ""))
            except Exception:
                rect = None
        self.end_roll.reset(float(entry.duration_s or 0.0), rect,
                            getattr(entry, "frame_width", 0) or 0,
                            getattr(entry, "frame_height", 0) or 0)

    def _end_roll_tick(self, playing: bool) -> None:
        """One poll's share of §18.16: every ``END_ROLL_POLLS`` polls inside
        the window, read the snapshot asked for last time, judge it, and ask
        for the next.  The read lags the ask by one sample on purpose —
        libVLC writes the file from its own thread, and a second is longer
        than it needs.  Paused samples nothing: the picture is not moving
        and neither is the position the watch keys on."""
        if self._player is None or self.end_roll.detected or not playing:
            return
        if self._duration_s > 0:
            self.end_roll.duration_s = self._duration_s
        if not self.end_roll.in_window(self._position_s):
            return
        self._end_roll_polls += 1
        if self._end_roll_polls < END_ROLL_POLLS:
            return
        self._end_roll_polls = 0
        plane = self._read_snapshot()
        if plane is not None and self.end_roll.observe(self._position_s,
                                                       plane):
            self._on_end_roll()
            return
        self._request_snapshot()

    def _request_snapshot(self) -> None:
        """Ask libVLC for the frame on screen, ``END_ROLL_SNAP_W`` wide with
        the height following the aspect.  A handle without the call (the
        smoke test's fake) or a vout not yet up is a quiet no."""
        take = getattr(self._player, "video_take_snapshot", None)
        if take is None:
            return
        try:
            self._snapshot_requested = (
                take(0, self._snapshot_path, END_ROLL_SNAP_W, 0) == 0)
        except Exception:
            self._snapshot_requested = False

    def _read_snapshot(self):
        """The frame asked for a sample ago, as a luma plane, or ``None``.
        The file is deleted once read so a snapshot that never came cannot
        be judged twice."""
        if not self._snapshot_requested:
            return None
        self._snapshot_requested = False
        try:
            image = QImage(self._snapshot_path)
        except Exception:
            image = None
        self._discard_snapshot()
        return luma_plane_from_image(image)

    def _discard_snapshot(self) -> None:
        self._snapshot_requested = False
        try:
            os.remove(self._snapshot_path)
        except OSError:
            pass

    def _on_end_roll(self) -> None:
        """The roll is called: raise the control and show the chrome once
        (Ian's call, 2026-09-05) — it hides again on the idle clock like
        any other revival, so a false positive costs one flash."""
        self.logged_button.show()
        self._show_next()                        # §18.17 — at the same time
        self._apply_layout()
        self.note_activity()
        self.chrome.update()

    def _on_logged_clicked(self) -> None:
        # §18.17: opening the log at the end is doing something other than
        # watching the next one — the clock stops, the control stays.
        self.cancel_countdown()
        media_id = self.media_id()
        if media_id:
            self.log_requested.emit(media_id)

    def hold_chrome(self, held: bool) -> None:
        """A surface of ``MainWindow``'s is opening (or closing) over this
        page.  The chrome is a top-level always above its owner, so while
        the log entry panel is up it must be DOWN and stay down — both
        revival paths honour this flag."""
        self._chrome_held = bool(held)
        if held:
            self._dismiss_chrome()
            self._idle.stop()
        else:
            self.show_chrome()

    def _on_ended(self):
        entry = self.current_entry()
        self._poll.stop()
        self.play_button.set_playing(False)
        self.show_chrome()
        # Set BEFORE the emit, because the emit comes back through this page.
        # ``MainWindow.on_playback_finished`` clears the resume point and then
        # calls ``close_player()``, which calls ``halt()``, which emits the
        # position — so without this the last poll's reading (a few seconds
        # short of the end) was written straight back over the clear, and a
        # finished film offered RESUME at 1:23:10 for ever.  The flag and not
        # a zeroed ``_position_s``: the scrub, the clock and the keymap all
        # read that number and a finished title should still LOOK finished.
        self._finished = True
        if not self._request or entry is None:
            return
        self.entry_finished.emit(self._request.media_id, entry.file_id)
        # §18.17.  The true end of a file is the end of its credits whether or
        # not the roll was called, so the Logged control comes up now if it
        # did not already (§18.16's rule: never for a title that has an
        # entry).  Then: a next episode gets the clock; nothing to offer and
        # the player closes as it always did.
        self.refresh_logged()
        if not self.logged_button.is_on() and self.logged_button.isHidden():
            self.logged_button.show()
        following = (self.next_entry()
                     if self._request.media_kind == "tv" else None)
        if following is None:
            self.playback_finished.emit(self._request.media_id,
                                        entry.file_id)
            return
        self._enter_end_state()

    # --------------------------------------------- §18.17 NEXT EPISODE
    def _show_next(self) -> None:
        """Raise the control without a clock — the end roll's moment: press
        it to skip the credits, or let them run."""
        if self._request is None or self._request.media_kind != "tv":
            return
        if self.next_entry() is None:
            return
        self.next_button.show()
        self._paint_next_label()
        self._apply_layout()

    def _enter_end_state(self):
        """The entry ended with an episode after it: the control comes up
        (or stays up) and ``PLAYER_NEXT_COUNTDOWN_S`` starts on its label."""
        self._end_state = True
        self.close_menus()
        self._countdown_s = PLAYER_NEXT_COUNTDOWN_S
        self.next_button.show()
        self._paint_next_label()
        self._apply_layout()
        self._countdown.start()
        self.show_chrome()

    def _leave_end_state(self):
        self._countdown.stop()
        self._countdown_s = -1
        self._end_state = False
        self.next_button.hide()

    def _paint_next_label(self):
        following = self.next_entry()
        where = following.episode_text() if following is not None else ""
        parts = ["Next episode"]
        if where:
            parts.append(where)
        if self._countdown_s >= 0:
            parts.append(str(self._countdown_s))
        self.next_button.set_label(" · ".join(parts))

    def _on_countdown_tick(self):
        if not self._end_state or self._countdown_s < 0:
            self._countdown.stop()
            return
        self._countdown_s -= 1
        if self._countdown_s <= 0:
            self.advance_to_next()
            return
        self._paint_next_label()

    def cancel_countdown(self):
        """Stop the clock and leave the control up: it still works, the
        number on it goes away.  Anything the user does at the end that is
        not *play the next one* calls this — Logged above all."""
        if self._countdown.isActive():
            self._countdown.stop()
            self._countdown_s = -1
            self._paint_next_label()

    def advance_to_next(self):
        """The next episode, now — the control, the clock reaching zero, or
        Return at the end.  ``step_episode`` is the same path the ``N`` key
        takes, so the two cannot diverge.  From the end roll this is the
        credits skipped; from the end it is the binge."""
        if self._request is None or self.next_entry() is None:
            return
        self.step_episode(1)

    def _emit_position(self):
        """The position worth keeping, or nothing.

        **Reaching the end is an absence, not a position** (§10.1: "watched
        none of it" and "finished it" are the same empty resume) — so an ended
        entry emits nothing at all rather than a number the receiver would have
        to know to throw away.

        ``_stale`` is the other way this page can stop having a position worth
        keeping: the VLC handle raised at the poll, so the last reading is of
        unknown age. Writing it would move the resume point *backwards* by
        however long the film kept playing afterwards, which is worse than
        leaving the previous one alone.
        """
        if self._finished or self._stale:
            return
        entry = self.current_entry()
        if self._request and entry is not None and self._position_s > 0:
            self.playback_position_changed.emit(
                self._request.media_id, entry.file_id, self._position_s)

    # ------------------------------------------------------------ idle chrome
    def note_activity(self):
        """Any gesture: show the chrome and rewind the idle clock."""
        if self._chrome_held:
            return
        if not self.chrome.isVisible():
            self.show_chrome()
        self._idle.start()

    def _poll_cursor(self, pos=None):
        """Bring the chrome back for a mouse Qt never sees — §18.10's stopgap.

        **The video is a NATIVE child window and it takes the mouse.**  While
        the chrome is hidden the cursor sits over libVLC's own HWND, which
        forwards nothing to Qt, so ``mouseMoveEvent`` never fires and the only
        thing that ever brought the chrome back was a key press.  Asking the OS
        where the cursor is works whoever owns the window under it.

        **It rides the existing 250 ms transport poll** rather than taking a
        timer of its own — one lifecycle to start, stop and reason about
        instead of two.  The cost is that a revival can lag the movement by up
        to one poll; Qt's own ``mouseMoveEvent`` still fires instantly wherever
        Qt *does* see the mouse, so that lag is only ever paid in the region
        this exists for.

        ``pos`` is a seam for the smoke test, which has no cursor to move.  It
        is not a dead default: the live path is the ``None`` one.

        **PERMANENT as of 2026-08-31 — §18.11, and the previous docstring said
        the opposite.**  It was written expecting the ``vmem`` rewrite, which
        would have put every pixel back inside Qt and made this dead weight.
        That is not the design any more: the video keeps its native window and
        its D3D11 vout, and the chrome moved out into a window of its own.  The
        mouse then splits cleanly in two — Qt sees everything while the chrome
        is SHOWN, and nothing at all while it is hidden — and this method is the
        whole of the second half.  **Do not delete it.**

        Which is also why it now returns early while the chrome is shown: real
        events are doing the work, and asking the OS where the cursor is four
        times a second to reach a conclusion Qt already delivered is waste.
        """
        pos = QCursor.pos() if pos is None else pos
        if pos == self._last_cursor_pos:
            return
        # Recorded even when the movement is ignored below, so that leaving the
        # page and coming back to the same pixel is not counted as a move.
        self._last_cursor_pos = pos
        # Shown means Qt owns the mouse again — see the docstring.  Recorded
        # first, above, so that the position never goes stale while the chrome
        # happens to be up.
        if not self.chrome.isHidden():
            # Since the chrome is masked to its bands (2026-12-06) the middle
            # of the picture is no longer the chrome's, so Qt may not see a
            # move there; keep the chrome up the way a real event would.
            if self.rect().contains(self.mapFromGlobal(pos)):
                self._idle.start()
            return
        # **Only movement over the page counts.**  ``QCursor.pos()`` is the
        # whole desktop: without this, typing in another window on another
        # monitor would jog the cursor a pixel and light the chrome up over a
        # film nobody is touching.
        if not self.rect().contains(self.mapFromGlobal(pos)):
            return
        self.note_activity()

    def show_chrome(self):
        if self._chrome_held:
            return
        # Placed BEFORE it is shown: a top-level that appears at a stale rect
        # and corrects itself a frame later is a visible jump (§18.11).
        self.sync_chrome_geometry()
        self.chrome.apply_mask()
        self.chrome.show()
        self.chrome.raise_()
        self.unsetCursor()
        self._idle.start()

    def _on_idle(self):
        """The cut — see the module docstring for why it is not a fade.
        Never while paused, never over an open flyout, and never in the
        unplayable state, whose chrome IS the page."""
        if self._player is None or self._notice:
            return
        if not self.play_button.is_showing_pause() or self._end_state:
            return                    # paused, never started, or ended (§18.17)
        if self.any_menu_open():
            self._idle.start()
            return
        self.chrome.hide()
        self.setCursor(Qt.BlankCursor)

    def mouseMoveEvent(self, event):
        self.note_activity()
        super().mouseMoveEvent(event)

    # -------------------------------------------------------------- keyboard
    def keyPressEvent(self, event):
        """§18.7's table, and nothing that is not in it.

        Implemented as a page handler because libVLC's own hotkeys live in an
        interface module this app does not run — the whole table is Qt's to
        own.  Every binding except the arrows is a VLC default; the arrows are
        keys VLC leaves free during playback, so nothing a VLC user knows is
        overridden.
        """
        key = event.key()
        self.note_activity()
        is_tv = (self._request is not None
                 and self._request.media_kind == "tv")
        if self._end_state and key in (Qt.Key_Return, Qt.Key_Enter,
                                       Qt.Key_Space):
            # §18.17 — at the end the play keys mean "the next one, now".
            # Space cannot toggle a pause on a player that has ended, so this
            # takes nothing from it.
            self.advance_to_next()
        elif key == Qt.Key_Space:
            self.toggle_pause()
        elif key == Qt.Key_Left:
            # **No ``and not is_tv``, since 2026-08-25.** §18.4 argues that a
            # TV episode has no on-screen skip *because* "seeking is the arrow
            # keys only" — and the code then disabled the arrows on TV, which
            # left an episode with no way to seek at all except dragging the
            # scrub. The slots are the thing that differs between a film and an
            # episode (P/N step episodes there); the arrows never were.
            self.seek_relative(-SKIP_SECONDS)
        elif key == Qt.Key_Right:
            self.seek_relative(SKIP_SECONDS)
        elif key == Qt.Key_P and is_tv:
            self.step_episode(-1)
        elif key == Qt.Key_N and is_tv:
            self.step_episode(1)
        elif key == Qt.Key_Up:
            self.set_volume(self._volume + VOL_STEP)
        elif key == Qt.Key_Down:
            self.set_volume(self._volume - VOL_STEP)
        elif key == Qt.Key_M:
            self.toggle_mute()
        elif key == Qt.Key_F:
            self.toggle_fullscreen()
        elif key == Qt.Key_B:
            self.cycle_track("audio")
        elif key == Qt.Key_V:
            self.cycle_track("subtitle")
        elif key == Qt.Key_Escape:
            if self.window().isFullScreen():
                self._leave_fullscreen()
            elif self.any_menu_open():
                self.close_menus()
            else:
                self.back_requested.emit()
        else:
            super().keyPressEvent(event)

    # -------------------------------------------------------------- geometry
    def sync_chrome_geometry(self):
        """**The contract: the chrome window's rect IS the page's rect, in
        screen coordinates.**  §18.11.

        The chrome is a top-level now, so nothing keeps it over the video for
        free the way a child widget's parent did.  Every path that can move the
        two apart has to call this: the page resizing, the window MOVING (which
        resizes nothing and so raises no event the page sees), a screen change,
        and being shown.  Miss one and the controls sit beside the film.
        """
        top_left = self.mapToGlobal(QPoint(0, 0))
        self.chrome.setGeometry(top_left.x(), top_left.y(),
                                self.width(), self.height())

    # The band's rows are drawn at the artboard's y and x (§18.3) and then
    # hung from the page's own bottom and right edges, so that a taller or
    # wider window keeps the transport on its margins.  Three things need the
    # same two numbers — the controls being placed, the slots being rebuilt,
    # and the text being painted beside them — so they are derived once.
    @staticmethod
    def _band_y(h: int) -> int:
        """The transport band's top for a page ``h`` tall."""
        return h - (theme.REF_H - theme.PLAYER_BAND_Y)

    @classmethod
    def _icon_row_y(cls, h: int) -> int:
        """Where the ``SHAPE_ICON`` diamonds sit, centred on the band's
        ``SHAPE_ENTRY`` play diamond."""
        return cls._band_y(h) + (theme.SHAPE_ENTRY - theme.SHAPE_ICON) // 2

    @staticmethod
    def _volume_x(w: int) -> int:
        """The mute diamond's x for a page ``w`` wide — the block keeps the
        artboard's distance from the right edge."""
        return (w - theme.SP_PAGE) - (theme.REF_W - theme.SP_PAGE
                                      - theme.PLAYER_VOL_X)

    def _apply_layout(self):
        self.video_surface.setGeometry(0, 0, self.width(), self.height())
        self.sync_chrome_geometry()
        w, h = self.chrome.width(), self.chrome.height()

        self.back_button.move(theme.SP_PAGE, theme.SP_PAGE)
        # §18.16 — right-anchored on the content edge, centred on the back
        # diamond's axis; it hangs from the page's right edge the way the
        # stream diamonds do.
        self.logged_button.move(
            w - theme.SP_PAGE - self.logged_button.width(),
            theme.SP_PAGE + (theme.SHAPE_ENTRY - theme.LOGGED_H) // 2)

        scrub_y = h - (theme.REF_H - theme.PLAYER_SCRUB_HIT_Y)
        self.scrub.setGeometry(theme.SP_PAGE, scrub_y,
                               max(1, w - 2 * theme.SP_PAGE), theme.HIT_MIN)

        self.play_button.move(theme.SP_PAGE, self._band_y(h))
        self._place_slots()

        icon_y = self._icon_row_y(h)
        vol_x = self._volume_x(w)
        self.mute_button.move(vol_x, icon_y)
        self.volume_track.move(vol_x + theme.SHAPE_ICON + theme.SP_SM, icon_y)

        x = w - theme.SP_PAGE - theme.SHAPE_ICON
        for button in (self.fullscreen_button, self.more_button,
                       self.subtitle_button, self.audio_button):
            button.move(x, icon_y)
            x -= theme.SHAPE_ICON + theme.SP_SM

        # §18.17 — NEXT EPISODE sits left of the Logged control on the top
        # scrim (or at the content edge when Logged is down), centred on the
        # back diamond's axis like everything on that line.
        right = w - theme.SP_PAGE
        if not self.logged_button.isHidden():
            right = self.logged_button.x() - theme.PLAYER_END_GAP
        self.next_button.move(
            right - self.next_button.width(),
            theme.SP_PAGE + (theme.SHAPE_ENTRY - theme.SHAPE_ACTION) // 2)
        self.chrome.raise_()

    def _place_slots(self):
        if self.slot_left is None or self.slot_right is None:
            return
        slot_y = (self._band_y(self.chrome.height())
                  + (theme.SHAPE_ENTRY - theme.SHAPE_ACTION) // 2)
        x = theme.SP_PAGE + theme.SHAPE_ENTRY + theme.SP_M
        self.slot_left.move(x, slot_y)
        self.slot_right.move(x + theme.SHAPE_ACTION + theme.SP_SM, slot_y)

    def time_readout_x(self) -> int:
        """Where the elapsed text begins — after the slots, ``SP_XL`` on."""
        return (theme.SP_PAGE + theme.SHAPE_ENTRY + theme.SP_M
                + 2 * theme.SHAPE_ACTION + theme.SP_SM + theme.SP_XL)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_layout()

    # ------------------------------------------------------------- the paint
    def paint_chrome_text(self, p: QPainter, w: int, h: int):
        """Everything on the chrome that is text: the title pair, the time
        readout, the volume readout, and the unplayable notice.  Painted by
        the chrome so it lives on the scrims, owned by the page so the state
        it reads has one home."""
        request = self._request
        # --- title pair, centred on the back diamond's axis ---------------
        axis = theme.SP_PAGE + theme.SHAPE_ENTRY / 2.0
        text_x = theme.SP_PAGE + theme.SHAPE_ENTRY + theme.SP_2XL
        text_w = w - text_x - theme.SP_PAGE
        # With the Logged control up (§18.16) the title elides before it
        # rather than running under it.
        if not self.logged_button.isHidden():
            text_w -= self.logged_button.width() + theme.SP_XL
        if not self.next_button.isHidden():
            text_w -= self.next_button.width() + theme.PLAYER_END_GAP
        if request is not None:
            entry = self.current_entry()
            line = (entry.episode_text() if entry is not None else "")
            line = line or request.meta_text
            title_h = theme.T_DISPLAY.px * theme.T_DISPLAY.leading
            line_h = theme.T_BODY.px * theme.T_BODY.leading
            gap = theme.RESUME_STACK[1]
            top = axis - (title_h + gap + line_h) / 2.0
            draw_text(p, QRectF(text_x, top, text_w, title_h),
                      request.title_text, theme.T_DISPLAY,
                      theme.TEXT_PRIMARY, Qt.AlignLeft | Qt.AlignVCenter,
                      elide=True)
            draw_text(p, QRectF(text_x, top + title_h + gap, text_w, line_h),
                      line, theme.T_BODY, theme.TEXT_SECONDARY,
                      Qt.AlignLeft | Qt.AlignVCenter, elide=True)

        # --- the unplayable state -----------------------------------------
        if self._notice:
            draw_text(p, QRectF(0, h / 2.0 - 20, w, 40), self._notice,
                      theme.T_BODY, theme.TEXT_SECONDARY, Qt.AlignCenter)

        # --- time readout: elapsed primary, the rest tertiary -------------
        readout_y = self._band_y(h)
        readout_h = theme.SHAPE_ENTRY
        elapsed = format_timestamp(self._position_s)
        total = format_timestamp(self._duration_s) if self._duration_s else ""
        x = self.time_readout_x()
        # Measured, never estimated — the account-name clipping fix's lesson,
        # plus T_MICRO's uppercase tracking, which no per-glyph guess gets
        # right on both DejaVu and Segoe.
        metrics_w = (QFontMetricsF(font_for(theme.T_MICRO))
                     .horizontalAdvance(elapsed)
                     + theme.T_MICRO.tracking * len(elapsed))
        draw_text(p, QRectF(x, readout_y, 120, readout_h), elapsed,
                  theme.T_MICRO, theme.TEXT_PRIMARY,
                  Qt.AlignLeft | Qt.AlignVCenter)
        if total:
            draw_text(p, QRectF(x + metrics_w + 4, readout_y, 140, readout_h),
                      "/ " + total, theme.T_MICRO, theme.TEXT_TERTIARY,
                      Qt.AlignLeft | Qt.AlignVCenter)

        # --- volume readout, SP_SM after the track ------------------------
        readout_x = (self._volume_x(w) + theme.SHAPE_ICON + theme.SP_SM
                     + theme.VOL_TRACK_W + theme.SP_SM)
        draw_text(p, QRectF(readout_x, self._icon_row_y(h),
                            theme.VOL_READOUT_W, theme.SHAPE_ICON),
                  "0" if self._muted else str(self._volume), theme.T_MICRO,
                  theme.TEXT_TERTIARY if self._muted else theme.TEXT_SECONDARY,
                  Qt.AlignLeft | Qt.AlignVCenter)
