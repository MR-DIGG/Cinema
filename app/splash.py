"""Splash screen: shown the instant the process starts.

Contains the program name and a looping, entirely procedural animation
(a turning film reel wrapped in a sweeping progress arc).  Nothing here
loads from disk, so the window can be on screen within a few
milliseconds of launch -- before any heavy import work begins.

Facet does not describe this screen -- it only covers the home page -- so
the port to ``theme`` §2 is colour only: every hex here became a role, and
nothing moved.  The two font sizes stay hard-coded for the same reason the
home page's do.  The one non-obvious mapping is the arc's dim backing
ring, which is an unfilled progress track and so takes ``LINE_TRACK``.
"""

from PySide6.QtCore import Qt, QTimer, QRectF, QPointF
from PySide6.QtGui import QPainter, QColor, QFont, QPen, QBrush, QPainterPath
from PySide6.QtWidgets import QWidget, QApplication

from . import theme


class SplashScreen(QWidget):
    """Frameless, centred, always-on-top boot window."""

    FPS = 60

    def __init__(self):
        super().__init__(
            None,
            Qt.FramelessWindowHint | Qt.SplashScreen | Qt.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(theme.SPLASH_W, theme.SPLASH_H)

        self._angle = 0.0          # reel rotation, degrees
        self._sweep = 0.0          # progress-arc head, degrees
        self._status = "Starting…"

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.setInterval(int(1000 / self.FPS))

        self._centre_on_screen()

    # ------------------------------------------------------------ lifecycle
    def _centre_on_screen(self):
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        self.move(
            area.center().x() - self.width() // 2,
            area.center().y() - self.height() // 2,
        )

    def start(self):
        self.show()
        self.raise_()
        self._timer.start()

    def stop(self):
        self._timer.stop()
        self.close()

    def set_status(self, text: str):
        """Called from the boot worker to narrate what is loading."""
        self._status = text
        self.update()

    # ------------------------------------------------------------ animation
    def _tick(self):
        # Two independent loops so the motion never visibly repeats in lockstep.
        self._angle = (self._angle + 1.1) % 360.0
        self._sweep = (self._sweep + 2.6) % 360.0
        self.update()

    # ------------------------------------------------------------- painting
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        self._paint_backdrop(p)
        self._paint_reel(p, QPointF(self.width() / 2, 130.0), 52.0)
        self._paint_wordmark(p)
        self._paint_status(p)
        p.end()

    def _paint_backdrop(self, p: QPainter):
        card = QRectF(0, 0, self.width(), self.height())
        path = QPainterPath()
        path.addRoundedRect(card, theme.SPLASH_RADIUS, theme.SPLASH_RADIUS)
        p.fillPath(path, QColor(theme.SURFACE_DEEP))
        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.RULE_W))
        p.drawPath(path.translated(0.5, 0.5))

    def _paint_reel(self, p: QPainter, c: QPointF, r: float):
        """A film reel: rim, hub, six sprocket holes -- all rotating."""
        # Sweeping progress arc around the reel (the 'loading' cue).
        ring = QRectF(c.x() - r - 14, c.y() - r - 14, (r + 14) * 2, (r + 14) * 2)
        p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.PROGRESS_W))
        p.drawArc(ring, 0, 360 * 16)
        p.setPen(QPen(QColor(theme.ACCENT_BASE), 3, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(ring, int(-self._sweep * 16), int(-110 * 16))

        p.save()
        p.translate(c)
        p.rotate(self._angle)

        # Rim.
        p.setPen(QPen(QColor(theme.TEXT_PRIMARY), 3))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(0, 0), r, r)

        # Hub.
        p.setBrush(QBrush(QColor(theme.TEXT_PRIMARY)))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(0, 0), 7, 7)

        # Six spokes + sprocket holes, evenly spaced.
        hole_r = r * 0.60
        for i in range(6):
            p.save()
            p.rotate(i * 60)
            p.setPen(QPen(QColor(theme.TEXT_SECONDARY), 2))
            p.drawLine(QPointF(0, -7), QPointF(0, -hole_r + 13))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
            p.drawEllipse(QPointF(0, -hole_r), 8, 8)
            p.setBrush(QBrush(QColor(theme.SURFACE_DEEP)))
            p.drawEllipse(QPointF(0, -hole_r), 4.5, 4.5)
            p.restore()

        p.restore()

    def _paint_wordmark(self, p: QPainter):
        font = QFont(theme.UI_FAMILIES[0], 46)
        font.setFamilies(theme.UI_FAMILIES)
        font.setLetterSpacing(QFont.AbsoluteSpacing, 6)
        p.setFont(font)
        p.setPen(QColor(theme.TEXT_PRIMARY))
        p.drawText(
            QRectF(0, 208, self.width(), 66),
            Qt.AlignHCenter | Qt.AlignVCenter,
            theme.APP_NAME,
        )

    def _paint_status(self, p: QPainter):
        font = QFont(theme.UI_FAMILIES[0], 9)
        font.setFamilies(theme.UI_FAMILIES)
        font.setLetterSpacing(QFont.AbsoluteSpacing, 1.5)
        p.setFont(font)
        p.setPen(QColor(theme.TEXT_SECONDARY))
        p.drawText(
            QRectF(0, 278, self.width(), 24),
            Qt.AlignHCenter | Qt.AlignVCenter,
            self._status.upper(),
        )
