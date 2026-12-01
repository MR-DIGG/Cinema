"""The tray icon, and the app icon it wears — §11.11.

Cinéma is a background app now: at sign-in it starts with no window at all,
the window's X hides rather than closes, and the §11.10 Remote server keeps
answering with nothing on screen.  An app in that state needs one place the
user can always find it, and on Windows that place is the notification area.
The icon is up for the life of the process; clicking it brings the window
up, and its menu holds the two things a hidden app has to offer — *Open* and
*Quit*.

``app_icon`` is the same mark, painted for every size Windows asks for, so
the tray, the taskbar button, Alt-Tab and every title bar wear one mark.
"""

from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from . import theme
from .widgets import diamond, draw_glyph


def _icon_pixmap(side: int) -> QPixmap:
    """One square of the icon at ``side`` px on a transparent ground."""
    image = QImage(side, side, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing, True)
    box = QRectF(0, 0, side, side)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(theme.ACCENT_BASE))
    p.drawPolygon(diamond(box, side * theme.APP_ICON_INSET))
    draw_glyph(p, "play", box.center().x(), box.center().y(),
               side * theme.APP_ICON_GLYPH, QColor(theme.TEXT_ON_ACCENT))
    p.end()
    return QPixmap.fromImage(image)


def app_icon() -> QIcon:
    """The app icon: the resume hero's play mark, alone on a transparent
    square, at every size in ``theme.APP_ICON_SIZES``.

    **Why this mark.**  It is the one mark the app already uses to mean
    "Cinéma plays" — the ``ACCENT_BASE`` diamond with the play glyph on it
    that sits on the hero (``home_page.py``, ``HERO_PLAY``) — and it is §4's
    own shape family, so the icon on the taskbar is the thing on the screen
    and not a logo drawn for the occasion.  It is also painted, which keeps
    the project at zero image assets: an ``.ico`` would have been the first
    file in the tree that is not source.

    **Why several sizes.**  Windows does not scale one bitmap; it picks the
    nearest of the sizes the icon offers, and it asks for a different one in
    every place — 16/20/24 in the tray by DPI, 24/32 on the taskbar, 48/64 in
    Alt-Tab, 16/20 in a title bar.  One size would be resampled everywhere
    else, and a two-pixel glyph resampled is a smudge.  Each size is painted
    at that size, antialiased, with the diamond's tips pulled
    ``APP_ICON_INSET`` in so they are not clipped to a flat pixel at 16.
    """
    icon = QIcon()
    for side in theme.APP_ICON_SIZES:
        icon.addPixmap(_icon_pixmap(side))
    return icon


class TrayIcon(QObject):
    """The notification-area icon, its two-row menu, and the two intents
    they carry.

    **The ``QMenu`` is the one OS-drawn surface this app borrows.**  §6
    records that no ``QMenu`` appears anywhere in the source and §11.6 spends
    a page on not borrowing OS-drawn surfaces; this is the one exception, and
    it is made for three reasons that hold nowhere else.  The
    tray lives in the OS's own surface, not in any window of ours;
    ``QSystemTrayIcon.setContextMenu`` accepts nothing but a ``QMenu``; and
    the app's ``FlyoutMenu`` is a child widget of a page — it clips to its
    window and cannot float over the taskbar, which is exactly where this
    menu has to open.  So the menu is Qt's, and it is dressed in the app's
    roles through a stylesheet — ``SURFACE_CONTROL`` ground, ``TEXT_PRIMARY``
    text, ``SURFACE_CONTROL_HOVER`` under the pointer, a ``LINE_CONTROL``
    hairline — so that it reads as Cinéma's and not as Windows'.  That is the
    whole of the exception: one menu, two rows, styled.

    The icon emits and never acts (§10.4): ``show_requested`` and
    ``quit_requested`` reach ``MainWindow``, which owns the window's
    visibility and the app's life.  A left click or a double click is a show
    request; a right click opens the menu by itself, which is why ``Context``
    is not one.

    ``stop`` hides the icon before the process exits because Windows does not
    notice a process going away: an icon whose owner has died stays in the
    tray as a ghost until the pointer passes over it.
    """

    show_requested = Signal()
    quit_requested = Signal()

    def __init__(self, icon: QIcon, parent=None):
        super().__init__(parent)
        self._started = False
        self._icon = QSystemTrayIcon(icon, self)
        self._icon.setToolTip(theme.APP_NAME)
        self.menu = QMenu()
        self.menu.setStyleSheet(
            "QMenu { background: %s; color: %s; border: 1px solid %s; "
            "padding: 4px 0; }"
            "QMenu::item { padding: 6px 18px; }"
            "QMenu::item:selected { background: %s; color: %s; }"
            % (theme.SURFACE_CONTROL, theme.TEXT_PRIMARY, theme.LINE_CONTROL,
               theme.SURFACE_CONTROL_HOVER, theme.TEXT_PRIMARY))
        self.open_action = self.menu.addAction("Open %s" % theme.APP_NAME)
        self.quit_action = self.menu.addAction("Quit %s" % theme.APP_NAME)
        # ``triggered`` carries a ``checked`` bool the two intents have no
        # use for, so each is re-emitted bare rather than relayed.
        self.open_action.triggered.connect(lambda *_: self.show_requested.emit())
        self.quit_action.triggered.connect(lambda *_: self.quit_requested.emit())
        self._icon.setContextMenu(self.menu)
        self._icon.activated.connect(self._on_activated)

    # ------------------------------------------------------------ intents
    def _on_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_requested.emit()

    # ---------------------------------------------------------- lifecycle
    def start(self):
        self._icon.show()
        self._started = True

    def stop(self):
        self._icon.hide()
        self._started = False

    def is_started(self) -> bool:
        return self._started

    def actions(self) -> list:
        return list(self.menu.actions())

    @staticmethod
    def available() -> bool:
        """Whether there is a tray for the icon to live in.  A staticmethod
        on the class rather than a module function so the question stays
        beside the object it is about — and the smoke test, which runs where
        the answer is always False, assigns over it exactly as it would a
        module attribute."""
        return QSystemTrayIcon.isSystemTrayAvailable()
