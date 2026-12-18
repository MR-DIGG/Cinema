"""Cinéma — entry point.

Boot order, and the reason for it:

  1. QApplication is constructed and the splash is shown *first*, before
     any application module is imported, so something is on screen within
     milliseconds of the process starting.
  2. Heavy initialisation (currently: locating libVLC) runs on a worker
     thread, leaving the GUI thread free to keep the splash animating.
  3. When loading finishes -- and no earlier than SPLASH_MIN_MS, so the
     splash never flickers past on a fast machine -- the splash is closed
     and the main window is shown in the same event-loop turn.  That is a
     hard cut, with no fade between the two.

A sign-in start (``--hidden``, §11.11) skips step 1 and the show in step 3:
there is no splash and no window, only the tray icon, and the first click on
it is what shows the window.  A second launch while the first copy runs asks
that copy to show itself and exits at once.

Run with:  python main.py
"""

import datetime
import sys

# The built Cinema.exe starts itself with ``--worker <module>`` for its
# background jobs; that must run before any Qt is imported.
from app.frozen import run_worker_if_asked
run_worker_if_asked(sys.argv)

from PySide6.QtCore import QElapsedTimer, QTimer
from PySide6.QtWidgets import QApplication

from app import startup, theme
from app.splash import SplashScreen


class Bootstrapper:
    """Owns the splash -> main-window handover."""

    def __init__(self, app: QApplication, profile_path=None, data_dir=None,
                 tags_path=None, log_path=None, hidden=False, registry=None,
                 shortcut_store=None, truly_secret=None,
                 started_by_truly=False):
        self.app = app
        # Every window in the app takes its icon from the application, and
        # this is the one place every window is built under — the splash
        # below, the main window and everything it opens.  Set here rather
        # than in ``main()`` so a boot driven without ``main()`` (the smoke
        # test's) wears it too; ``main()``'s only window that is not built
        # under a Bootstrapper is the "already running" splash, which has
        # neither a title bar nor a taskbar button to show one on.
        from app.tray import app_icon
        app.setWindowIcon(app_icon())
        # The profile's ``--data-dir``-style seam, and the only reason this
        # takes an argument at all: without it the smoke test would read and
        # rewrite the real profile of whoever ran it, which is the one file in
        # the program that nothing can rebuild.  ``None`` is the real location.
        self.profile_path = profile_path
        # The library's half of the same seam.  It is opened read-only, so it
        # cannot destroy anything -- but a test that renders its rails out of
        # the tester's own library asserts against their disk, not the code.
        self.data_dir = data_dir
        # The third seam, and the one that matters most for the same reason
        # the first one does: ``user_tag.db`` is authored by hand and nothing
        # rebuilds it, so a test run must never open the real one.
        self.tags_path = tags_path
        # The fourth seam, and the strongest case of the four: ``user_log.db``
        # holds every review the user has ever written and nothing rebuilds it.
        self.log_path = log_path
        #: §11.11 — a sign-in start: no splash, and no window until the tray
        #: icon is clicked (or a second launch asks).
        self.hidden = bool(hidden)
        #: The fifth seam: the registry the Run entry is reconciled in.
        #: ``None`` is the real one on Windows and nothing elsewhere; the
        #: smoke test passes a ``DictRegistry`` so a run never touches HKCU.
        self.registry = registry
        #: The sixth: where the two shortcuts are written (``app/shortcut``).
        #: ``None`` is the shell on Windows and nothing elsewhere; the smoke
        #: test passes a ``DictShortcutStore`` so a run writes no ``.lnk``.
        self.shortcut_store = shortcut_store
        #: Truly's door (``app/truly``): opened after the window exists when
        #: a secret is given.  ``main()`` gives one; the smoke test does not,
        #: so a test run never listens on a port.
        self.truly_secret = truly_secret
        self.started_by_truly = bool(started_by_truly)
        self.truly = None
        #: A show request that arrived while the window was still being
        #: built hidden — honoured from ``_cut_to_main``.
        self._show_when_built = False
        self.splash = SplashScreen()
        self.main_window = None
        self.controller = None
        self._clock = QElapsedTimer()

    def run(self):
        self._clock.start()
        if not self.hidden:
            self.splash.start()
        # Give Qt one turn to actually paint the splash before the boot
        # thread starts competing for the interpreter.  Hidden, there is
        # nothing to paint, but the turn costs nothing and keeps one path.
        QTimer.singleShot(0, self._begin_loading)

    def _begin_loading(self):
        from app.loader import BootController

        self.controller = BootController(profile_path=self.profile_path,
                                         data_dir=self.data_dir,
                                         tags_path=self.tags_path,
                                         log_path=self.log_path)
        # Connected hidden as well: the splash is built either way and a
        # status nobody sees is harmless, where a branch here is a second
        # boot path to keep true.
        self.controller.progress.connect(self.splash.set_status)
        self.controller.finished.connect(self._on_loaded)
        self.controller.start()

    def _on_loaded(self, ctx):
        # The minimum is the splash's — it exists so the splash never flickers
        # past — and a hidden boot has no splash, so it cuts at once.
        remaining = 0 if self.hidden else theme.SPLASH_MIN_MS - self._clock.elapsed()
        QTimer.singleShot(max(0, int(remaining)), lambda: self._cut_to_main(ctx))

    def _build_window(self, ctx):
        """``MainWindow(ctx)``, and nothing else — the seam the smoke test
        overrides with a stub so the show/hide branch of ``_cut_to_main`` can
        be asserted without booting a second real window.  The import is
        inside so a test that swaps ``app.main_window.MainWindow`` still hits
        its stand-in."""
        from app.main_window import MainWindow

        return MainWindow(ctx)

    def present_main(self):
        """A second launch asked for the window (``ShowRequestServer``).
        Shown now if it exists; remembered if the boot is still under way,
        so a click that arrives during a hidden boot is not lost."""
        if self.main_window is not None:
            self.main_window.present()
        else:
            self._show_when_built = True

    def _cut_to_main(self, ctx):
        """The hard cut.  **The splash comes down even if this raises.**

        Everything here runs inside a ``QTimer`` slot, and PySide6 prints a
        slot's traceback to stderr and then returns normally — so before the
        ``try``, any failure in ``MainWindow(ctx)`` left a frameless,
        always-on-top, close-button-less splash animating at 60 fps over an
        empty session, with no window behind it and no way out but Task
        Manager.  ``loader.BootWorker.run`` wraps its own half in a ``finally``
        for exactly this reason; the handover one layer up had no equivalent.

        The splash is stopped in the ``finally`` rather than at the end, and
        the exception is re-raised rather than swallowed: a boot that failed
        should still say so on stderr and still leave nothing on screen
        pretending to load.  ``SplashScreen.stop`` is ``_timer.stop()`` and
        ``close()``, both of which are no-ops on a splash that was never
        started, so the ``finally`` is safe on a hidden boot too.

        **§11.11, after the window exists:** the Run entry is reconciled
        (``StartupRegistration.reconcile`` — the boot is the first moment
        anything can notice a moved folder), the icon file is painted and
        the two shortcuts reconciled on the same terms (``app/shortcut``),
        the tray is attached when there is one, and the window is shown
        unless the boot is hidden.  **A
        hidden boot with no tray shows the window anyway**: an app with no
        icon anywhere on the screen is an app the user cannot find, and
        hiding it would be worse than the console it was hidden to avoid.
        """
        from app import shortcut
        from app.local_data.paths import Layout
        from app.startup import StartupRegistration
        from app.tray import TrayIcon
        from app.window_decoration import warn_once

        try:
            self.main_window = self._build_window(ctx)
            self.main_window.center_on_screen()
            registration = StartupRegistration(self.registry)
            preferences = getattr(ctx, "preferences", None)
            enabled = bool(getattr(preferences, "startup_enabled", True))
            warn_once("startup entry could not be reconciled",
                      registration.reconcile(enabled))
            self.main_window.set_startup(registration)
            # The double-clickable Cinéma: the icon file first, because the
            # shortcuts name it, then the shortcuts through the same seam
            # pattern as the Run entry.
            icon_path = Layout(self.data_dir).root / shortcut.ICON_FILE
            warn_once("app icon file could not be written",
                      shortcut.write_icon(self.app.windowIcon(), icon_path))
            shortcuts = shortcut.Shortcuts(self.shortcut_store, icon_path)
            desktop = bool(getattr(preferences, "desktop_shortcut_enabled", True))
            warn_once("shortcuts could not be reconciled",
                      shortcuts.reconcile(desktop))
            self.main_window.set_shortcuts(shortcuts)
            if self.truly_secret:
                from app.truly import TrulyServer
                self.truly = TrulyServer(self.main_window, self.truly_secret,
                                         self.started_by_truly,
                                         self.main_window)
                if self.truly.start():
                    self.main_window.set_truly(self.truly)
                else:
                    print("cinema: Truly connection unavailable — %s"
                          % self.truly.error, file=sys.stderr, flush=True)
            tray_available = TrayIcon.available()
            if tray_available:
                self.main_window.set_tray(
                    TrayIcon(self.app.windowIcon(), self.main_window))
            if not self.hidden or self._show_when_built or not tray_available:
                self.main_window.show()
                self.main_window.raise_()
                self.main_window.activateWindow()
        finally:
            self.splash.stop()


#: How long the "already running" splash stays up before the second copy
#: exits.  Long enough to read one sentence, short enough not to feel stuck.
SECOND_COPY_MS = 4000

#: Past this size the crash log is started afresh rather than appended to.
LOG_TRUNCATE_BYTES = 1024 * 1024


def attach_log(root=None):
    """Give a console-less process somewhere for a traceback to go.

    The launcher's console (``Run Cinema.cmd``) is what makes a crash readable
    today: the window stays open with the traceback in it.  A sign-in start
    runs under ``pythonw.exe`` and has no console — ``sys.stdout`` and
    ``sys.stderr`` are ``None`` — so a traceback, a ``warn_once`` line or a
    swallowed slot exception goes nowhere and a crash looks like an app that
    never started.  So when there is no stderr, ``cinema.log`` in the data
    folder is made the console: opened for append, line-buffered so a crash
    mid-line still lands, truncated first once it is over a megabyte, and
    headed with the moment and the arguments so one file can tell two boots
    apart.  With a console present nothing is touched — the console is the
    better place, and a file nobody looks at is not.

    Returns the path written to, or ``None`` when there was nothing to do.
    ``root`` is the smoke test's seam; the real data folder otherwise.
    """
    if sys.stderr is not None:
        return None
    from app.local_data.paths import Layout

    path = Layout(root).root / "cinema.log"
    try:
        if path.exists() and path.stat().st_size > LOG_TRUNCATE_BYTES:
            path.write_text("", encoding="utf-8")
        stream = open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return None
    sys.stdout = stream
    sys.stderr = stream
    print("=== %s %s ===" % (datetime.datetime.now().isoformat(timespec="seconds"),
                             sys.argv), flush=True)
    return path


def acquire_single_instance(data_dir=None):
    """Take the run lock, or return ``None`` if another copy holds it.

    **Every profile write rewrites the whole of ``profiles.json`` from a
    snapshot taken at ``load()``**, and ``UserLog.set_log_text`` writes a whole
    prose column the same way.  Two copies of the app therefore do not
    interleave — the second one to write wins outright, and everything the
    first did since it started is gone with no error anywhere.  Reproduced:
    twelve watchlist adds, a rename, a resume point and a Top 4 pick, erased by
    one watchlist add in a second window.

    A lock is the honest fix rather than merge-on-write: these files have no
    per-record identity to merge on, and inventing one to support a second
    window nobody wants is a large amount of machinery for a case the app has
    no use for.

    ``QLockFile`` and not a plain file, because it records the owning pid and
    **breaks a stale lock by itself** when that process is gone — which is what
    stops a hard kill or a power cut from locking the user out of their own
    app until they find a file to delete.
    """
    from PySide6.QtCore import QLockFile
    from app.local_data.paths import Layout

    root = Layout(data_dir).root
    root.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(root / "cinema.lock"))
    lock.setStaleLockTime(0)          # 0 == judge staleness by the pid, not a clock
    if not lock.tryLock(100):
        return None
    return lock


def main() -> int:
    # First, before anything can print: under pythonw there is no stderr
    # until this has run.
    attach_log()
    # And before any window exists — the taskbar reads the id when the first
    # window is shown, and a window shown under python.exe's identity keeps
    # it (``startup.set_app_user_model_id``).
    from app.window_decoration import warn_once
    warn_once("app identity", startup.set_app_user_model_id())

    from app import truly
    # Started by Truly: the sign-in start's no-window boot, tray icon only.
    by_truly = truly.BACKGROUND_ARG in sys.argv
    hidden = startup.HIDDEN_ARG in sys.argv or by_truly
    app = QApplication(sys.argv)
    app.setApplicationName(theme.APP_NAME)
    app.setApplicationVersion(theme.APP_VERSION)
    app.setOrganizationName(theme.APP_NAME)

    from app.local_data.paths import Layout
    channel = startup.instance_channel(Layout(None).root)

    lock = acquire_single_instance()
    if lock is None and by_truly:
        # Truly wanted us running and we already are: the running copy is
        # the one she talks to.  Never pop its window up for her.
        return 0
    if lock is None:
        # §11.11: a second launch is a request to see the running copy.  It
        # asks over the channel and exits with nothing on screen; the splash
        # below is only for a first copy that does not answer.
        if startup.ask_running_copy_to_show(channel):
            return 0
        # Said on the splash rather than in a message box: it is the one
        # surface this program has before a window exists, and §11.6 spends a
        # page on not borrowing OS-drawn ones.  It is a stopgap — the sentence
        # is right, the surface is a decision still to make.
        splash = SplashScreen()
        splash.start()
        splash.set_status("Cinéma is already running — close the other window")
        QTimer.singleShot(SECOND_COPY_MS, app.quit)
        app.exec()
        return 1

    # Vertical sync On for Cinema.exe in the NVIDIA driver, checked on every
    # start (Ian kept finding it switched off; without it playback tears) —
    # see ``app/nvidia_profile``.  Background, silent, writes only if needed.
    try:
        from app import nvidia_profile
        nvidia_profile.ensure_profile_in_background()
    except Exception:                                 # noqa: BLE001
        pass

    # Truly's secret and connection file.  A failure here costs only the
    # connection, never the app.
    truly_secret = None
    try:
        truly_secret = truly.load_or_make_secret(Layout(None).root)
        truly.write_connection_file(truly_secret, truly.start_path())
    except Exception as exc:                          # noqa: BLE001
        print("cinema: Truly connection file not written — %s" % exc,
              file=sys.stderr, flush=True)

    boot = Bootstrapper(app, hidden=hidden, truly_secret=truly_secret,
                        started_by_truly=by_truly)
    # Listening before the boot starts, so a second launch during a long
    # boot is remembered rather than refused.
    show_server = startup.ShowRequestServer(app)
    show_server.show_requested.connect(boot.present_main)
    if not show_server.start(channel):
        print("cinema: show-request channel unavailable — %s"
              % show_server.errorString(), file=sys.stderr, flush=True)
    boot.run()
    code = app.exec()
    show_server.close()
    lock.unlock()
    return code


if __name__ == "__main__":
    sys.exit(main())
