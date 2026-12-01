"""S1 — the compositing spike for LAYOUT.md §18.11.  THROWAWAY.  Delete after.

This file exists to answer ONE question before a single line of
``app/player_page.py`` is touched:

    can a frameless translucent top-level Qt window composite over a native
    child window that libVLC's D3D11 vout is painting into?

Nothing here shares code with the app on purpose.  §18.10's spike shipped
inside the production page and the verdict cost a whole build; this one is
forty lines in its own file and is deleted whatever the answer.

    python spike_overlay.py "D:\\path\\to\\a 4K HDR film.mkv"

WHAT TO LOOK FOR — four questions, one run:

  (a) COMPOSITING.  Is the film visible THROUGH the two grey scrims at the top
      and bottom?  If the scrims are solid grey rectangles, S1 is RED and the
      whole of §18.11 is dead.  This is the question; the rest are details.
  (b) MOUSE.  Move onto the big diamond-ish button.  Does it lighten on hover,
      and does clicking it toggle pause?  Watch the console for HOVER/CLICK.
  (c) PICTURE.  Does the film still play smoothly, and does an HDR file still
      look like HDR (deep blacks, bright speculars) rather than flat and grey?
      This is the thing vmem would cost, so judge it now while you can see it.
  (d) SURVIVAL.  Press F for fullscreen and back.  Drag the window to your
      other monitor.  Does the overlay follow, stay on top, and stay aligned?

  H hides the overlay for two seconds, then the cursor poll brings it back —
    that is the §18.11 "chrome hidden" state, the one _poll_cursor exists for.
  Q quits.
"""

import sys

try:                    # --diagnose needs no libVLC; do not fail the run
    import vlc
except Exception:
    vlc = None
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QLinearGradient, QPainter
from PySide6.QtWidgets import QApplication, QMainWindow, QWidget


class VideoSurface(QWidget):
    """Exactly what app/player_page.py does today: a native child for set_hwnd."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("background: #000000;")
        self.setAutoFillBackground(True)
        self.setFocusPolicy(Qt.NoFocus)

    def go_native(self):
        self.setAttribute(Qt.WA_DontCreateNativeAncestors, True)
        self.setAttribute(Qt.WA_NativeWindow, True)
        self.setAttribute(Qt.WA_PaintOnScreen, True)


class ChromeWindow(QWidget):
    """§18.11's proposal: the chrome as a frameless translucent TOP-LEVEL.

    Top level is the whole point.  WA_TranslucentBackground on a child has
    nothing to composite against (that is §18.10's first symptom); at top
    level the window manager blends it against whatever is already on the
    desktop, including another window's D3D content.
    """

    def __init__(self, owner):
        super().__init__(owner, Qt.Tool | Qt.FramelessWindowHint
                         | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        # So a click here does not take activation from the main window --
        # §18.7's keymap is a handler on the PAGE and dies if focus moves.
        self.setWindowFlag(Qt.WindowDoesNotAcceptFocus, True)
        self.setMouseTracking(True)
        self._hover = False
        self.on_click = lambda: None

    # the button is a rect in the bottom scrim; no widget, nothing to go wrong
    def button_rect(self):
        return (40, self.height() - 110, 220, 60)

    def _in_button(self, pos):
        x, y, w, h = self.button_rect()
        return x <= pos.x() <= x + w and y <= pos.y() <= y + h

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        grey = QColor("#14161A")

        top = QLinearGradient(0, 0, 0, 160)
        grey.setAlphaF(0.72)
        top.setColorAt(0.0, QColor(grey))
        grey.setAlphaF(0.0)
        top.setColorAt(1.0, QColor(grey))
        p.fillRect(0, 0, self.width(), 160, top)

        bottom = QLinearGradient(0, self.height() - 220, 0, self.height())
        grey.setAlphaF(0.0)
        bottom.setColorAt(0.0, QColor(grey))
        grey.setAlphaF(0.72)
        bottom.setColorAt(1.0, QColor(grey))
        p.fillRect(0, self.height() - 220, self.width(), 220, bottom)

        x, y, w, h = self.button_rect()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 200 if self._hover else 90))
        p.drawRect(x, y, w, h)
        p.setPen(QColor("#14161A" if self._hover else "#FFFFFF"))
        p.drawText(x + 16, y + 36, "HOVER ME / CLICK ME")

        p.setPen(QColor(255, 255, 255, 220))
        p.drawText(40, 60, "(a) can you see the film through these scrims?")
        p.drawText(40, 90, "F fullscreen   H hide 2s   Q quit")

    def mouseMoveEvent(self, event):
        was, self._hover = self._hover, self._in_button(event.position().toPoint())
        if was != self._hover:
            print("HOVER", self._hover, flush=True)
            self.update()

    def mousePressEvent(self, event):
        if self._in_button(event.position().toPoint()):
            print("CLICK", flush=True)
            self.on_click()


class Main(QMainWindow):
    def __init__(self, path):
        super().__init__()
        self.setWindowTitle("S1 — §18.11 compositing spike")
        self.resize(1440, 900)
        self.video = VideoSurface(self)
        self.setCentralWidget(self.video)

        self.chrome = ChromeWindow(self)
        self.chrome.on_click = self.toggle_pause

        self._instance = vlc.Instance()
        self._player = self._instance.media_player_new()
        self._player.set_media(self._instance.media_new(path))

        # the poll that is §18.11's permanent mechanism for the hidden state
        self._last = None
        self._poll = QTimer(self)
        self._poll.setInterval(250)
        self._poll.timeout.connect(self._poll_cursor)
        self._poll.start()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._start)

    def _start(self):
        self.video.go_native()
        wid = int(self.video.winId())
        if sys.platform.startswith("win"):
            self._player.set_hwnd(wid)
        elif sys.platform == "darwin":
            self._player.set_nsobject(wid)
        else:
            self._player.set_xwindow(wid)
        self._player.play()
        self.chrome.show()
        self.sync()
        handle = self.windowHandle()
        if handle is not None:
            handle.screenChanged.connect(lambda _s: self.sync())
        print("libvlc", vlc.libvlc_get_version(), flush=True)

    def sync(self):
        """The geometry contract: chrome rect == video rect, in SCREEN coords."""
        self.chrome.setGeometry(
            self.video.mapToGlobal(QPoint(0, 0)).x(),
            self.video.mapToGlobal(QPoint(0, 0)).y(),
            self.video.width(), self.video.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.sync()

    def moveEvent(self, event):
        super().moveEvent(event)
        self.sync()

    def toggle_pause(self):
        self._player.pause()

    def _poll_cursor(self):
        pos = QCursor.pos()
        if pos == self._last:
            return
        self._last = pos
        if not self.chrome.isVisible() and self.geometry().contains(pos):
            print("POLL revived the overlay", flush=True)
            self.chrome.show()

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_Q:
            self.close()
        elif key == Qt.Key_F:
            self.showNormal() if self.isFullScreen() else self.showFullScreen()
            QTimer.singleShot(120, self.sync)
        elif key == Qt.Key_H:
            self.chrome.hide()
            print("overlay hidden — move the mouse", flush=True)

    def closeEvent(self, event):
        self._player.stop()
        self.chrome.close()
        super().closeEvent(event)


# =========================================================== S2, the hairline
# Added 2026-08-31 after the first border fix did NOT remove the white line.
# Two independent things decorate a top-level window from outside its own
# painting, and the first fix only addressed one.  Rather than guess a third
# time, this turns each one on and off by hand so the eye decides.
#
#     python spike_overlay.py --diagnose
#
# A dark parent, and over it a translucent frameless Qt.Tool window — the same
# flags PlayerChrome uses — washed magenta so any edge is obvious.  Then:
#
#     0   Qt's default.  The line SHOULD be visible here.  If it is not,
#         nothing below matters and the line is coming from the app's own
#         painting, not from Windows.
#     1   DWM only    — border colour NONE + corners DONOTROUND
#     2   styles only — clear WS_THICKFRAME | WS_BORDER | WS_DLGFRAME
#     3   both        — what the app now does
#
# Whichever number makes the line go is the answer.  Every press prints the
# style word before and after and the HRESULT of each DWM call.

DWMWA_WINDOW_CORNER_PREFERENCE, DWMWA_BORDER_COLOR = 33, 34
DWMWA_COLOR_NONE, DWMWA_COLOR_DEFAULT = 0xFFFFFFFE, 0xFFFFFFFF
DWMWCP_DEFAULT, DWMWCP_DONOTROUND = 0, 1
GWL_STYLE = -16
WS_BORDER, WS_DLGFRAME, WS_THICKFRAME = 0x00800000, 0x00400000, 0x00040000
SWP_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020   # NOSIZE NOMOVE NOZORDER NOACTIVATE FRAMECHANGED


class Probe(QWidget):
    """The chrome's flags exactly, over a dark parent, washed so edges show."""

    def __init__(self, owner):
        super().__init__(owner, Qt.Tool | Qt.FramelessWindowHint
                         | Qt.NoDropShadowWindowHint
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._original_style = None

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(200, 0, 160, 150))
        p.setPen(QColor(255, 255, 255, 230))
        p.drawText(24, 40, "0 default   1 DWM   2 styles   3 both   Q quit")
        p.drawText(24, 70, "look at the OUTER edge of this magenta block")

    def apply(self, mode):
        if not sys.platform.startswith("win"):
            print("not Windows — nothing here to strip", flush=True)
            return
        import ctypes
        hwnd = int(self.winId())
        dwm, user32 = ctypes.windll.dwmapi, ctypes.windll.user32
        if self._original_style is None:
            self._original_style = user32.GetWindowLongW(hwnd, GWL_STYLE) & 0xFFFFFFFF

        want_dwm = mode in (1, 3)
        colour = ctypes.c_uint(DWMWA_COLOR_NONE if want_dwm else DWMWA_COLOR_DEFAULT)
        hr_b = dwm.DwmSetWindowAttribute(hwnd, DWMWA_BORDER_COLOR,
                                         ctypes.byref(colour), ctypes.sizeof(colour))
        corner = ctypes.c_int(DWMWCP_DONOTROUND if want_dwm else DWMWCP_DEFAULT)
        hr_c = dwm.DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE,
                                         ctypes.byref(corner), ctypes.sizeof(corner))

        style = self._original_style
        if mode in (2, 3):
            style = style & ~(WS_BORDER | WS_DLGFRAME | WS_THICKFRAME)
        user32.SetWindowLongW(hwnd, GWL_STYLE, style)
        user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_FLAGS)
        print("mode %d | build %s | style 0x%08X -> 0x%08X | border hr=%s corner hr=%s"
              % (mode, sys.getwindowsversion().build, self._original_style,
                 style, hr_b, hr_c), flush=True)


class Diagnose(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("S2 — where is the hairline coming from?")
        self.resize(900, 600)
        base = QWidget()
        base.setStyleSheet("background: #101216;")
        self.setCentralWidget(base)
        self.probe = Probe(self)

    def showEvent(self, event):
        super().showEvent(event)
        self.probe.show()
        self.sync()
        QTimer.singleShot(0, lambda: self.probe.apply(0))

    def sync(self):
        tl = self.centralWidget().mapToGlobal(QPoint(60, 60))
        self.probe.setGeometry(tl.x(), tl.y(),
                               self.centralWidget().width() - 120,
                               self.centralWidget().height() - 120)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.sync()

    def moveEvent(self, event):
        super().moveEvent(event)
        self.sync()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Q:
            self.close()
        elif event.key() in (Qt.Key_0, Qt.Key_1, Qt.Key_2, Qt.Key_3):
            self.probe.apply(int(event.text()))


if __name__ == "__main__":
    if "--diagnose" in sys.argv:
        app = QApplication(sys.argv)
        win = Diagnose()
        win.show()
        sys.exit(app.exec())
    if len(sys.argv) < 2:
        raise SystemExit('usage: python spike_overlay.py "<path to a 4K HDR file>"\n'
                         '   or: python spike_overlay.py --diagnose')
    if vlc is None:
        raise SystemExit("python-vlc not importable; --diagnose still works")
    app = QApplication(sys.argv)
    win = Main(sys.argv[1])
    win.show()
    sys.exit(app.exec())
