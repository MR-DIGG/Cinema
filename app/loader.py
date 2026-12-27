"""Background boot work.

Everything slow that must happen before the home page can appear runs
here, on a worker thread, so the splash animation keeps turning at a
steady 60 fps instead of freezing.  Right now the only real step is
locating libVLC; add further steps to ``_STEPS`` as the app grows.
"""

import datetime

from PySide6.QtCore import QObject, QThread, Signal

from . import backup as backup_module
from . import preferences as preferences_module


#: Put a file with this name beside ``Cinema.exe`` and libVLC writes a
#: detailed log to ``VLC_LOG_FILE`` in the same folder: which output and
#: decoder it picked, and every frame it shows late or drops.  Off unless the
#: file is there — it is a diagnosis, made for the tearing hunt (2026-12-06).
VLC_LOG_FLAG = "vlc-log-on.txt"
VLC_LOG_FILE = "vlc-log.txt"


def _with_debug_log(args):
    try:
        import os
        import sys
        if not getattr(sys, "frozen", False):
            return args
        folder = os.path.dirname(os.path.abspath(sys.executable))
        if not os.path.exists(os.path.join(folder, VLC_LOG_FLAG)):
            return args
        args = [a for a in args if a != "--quiet"]
        return args + ["--verbose=2", "--file-logging",
                       "--logfile=" + os.path.join(folder, VLC_LOG_FILE)]
    except Exception:
        return args


def make_vlc_instance(args):
    """``(instance, version, error)`` for one set of libVLC arguments.

    Module-level rather than a ``BootWorker`` method because the window calls
    it again when the Playback screen changes something (§11.9): the same
    function at boot and at rebuild is what makes the two players identical.
    Never raises — a bad argument is a sentence, and the app runs without a
    player exactly as it does when libVLC is not installed.
    """
    args = _with_debug_log(list(args))
    try:
        import vlc  # type: ignore
        instance = vlc.Instance(*[str(a) for a in args])
        if instance is None:
            return None, None, "libVLC refused the arguments %r" % (list(args),)
        version = vlc.libvlc_get_version().decode("utf-8", "replace")
        return instance, version, ""
    except Exception as exc:  # ImportError, OSError, NameError...
        return None, None, str(exc)


class AppContext:
    """Whatever the boot phase produced, handed to the main window."""

    def __init__(self):
        self.vlc_available = False
        self.vlc_version = None
        self.vlc_instance = None
        #: The ``UserProfile`` — ``LAYOUT.md`` §10.3.  It rides in here exactly
        #: as ``vlc_instance`` does, which is what the boot architecture was
        #: built for.  Unlike ``vlc_instance`` it is **read**: the settings
        #: window edits it and the home page will display it.
        self.profile = None
        #: The ``Library`` — ``LAYOUT.md`` §10.2, build item 12.  It rides in
        #: exactly as the profile does, and for the same reason: both pages read
        #: it, so the main window has to be the one place that answers "which
        #: library is this app running on".
        self.library = None
        #: The ``UserTags`` — ``LAYOUT.md`` §9.7.  The third object that rides
        #: in exactly as the profile does, and for the third time the same
        #: reason: both pages read it and the main window has to be the one
        #: place that answers which one is running.
        self.tags = None
        #: ``WatchLogs``, the film log and the TV log — §17.1.  The fourth field the UI reads, and it rides in
        #: exactly as the other three do.  Per-account, unlike ``tags``, so the
        #: page that reads it has to ask the profile which account first.
        self.logs = None
        #: ``Preferences`` — §11.8/§11.9.  The fifth, read BEFORE libVLC is
        #: started because it decides what libVLC is started with.
        self.preferences = None
        #: What the boot-time backup did, for the Manage Data row: a path, a
        #: sentence, or ``""`` when no folder is chosen.
        self.backup_note = ""
        self.errors = []


class BootWorker(QObject):
    """Runs on its own QThread; talks to the splash via signals."""

    progress = Signal(str)          # status text for the splash
    finished = Signal(object)       # emits the populated AppContext

    def __init__(self, profile=None, library=None, tags=None, logs=None,
                 parent=None, preferences=None):
        super().__init__(parent)
        # Fifth.  Not a QObject — it has no signal, the window applies its
        # changes itself — but handed in for the same seam as the others: the
        # smoke test points it at a sandbox.
        self._preferences = preferences
        # Handed in already constructed rather than built here.  A ``QObject``
        # created on this thread would keep this thread's affinity after the
        # thread is destroyed, and its queued connections would then silently
        # never deliver -- a profile whose ``profile_changed`` nobody hears
        # looks exactly like a UI that ignores the user.  So the object is made
        # on the GUI thread by ``BootController`` and only *filled* here, which
        # is the slow half and the reason §10.3 put it on this thread at all.
        self._profile = profile
        # Same rule, same reason.  ``Library`` carries ``library_changed``, and
        # a QObject built on this thread would emit it into a thread that no
        # longer exists the moment Match republishes the file.
        self._library = library
        # Third time, same rule: ``UserTags`` carries ``tags_changed`` and a
        # QObject built on this thread would emit it into a thread that no
        # longer exists by the time anybody ticks anything.
        self._tags = tags
        # Fourth, and the rule has not moved: ``WatchLogs`` carries
        # ``log_changed``, and the Log page is built entirely out of listeners
        # to it.
        self._logs = logs

    def run(self):
        ctx = AppContext()
        # ``finished`` is emitted from a ``finally``, and that is the whole
        # reason this method has one.  Nothing downstream of it is optional:
        # the splash is frameless, always-on-top and has no close button, and
        # it is closed only by the handover this signal starts.  A step that
        # raises without it leaves the user with a spinner they can end only by
        # killing the process -- PySide6 swallows the traceback, so there is not
        # even anything on screen to explain it.
        try:
            self.progress.emit("Loading interface")
            QThread.msleep(150)

            self.progress.emit("Reading preferences")
            self._load_preferences(ctx)

            self.progress.emit("Locating libVLC")
            self._probe_vlc(ctx)

            self.progress.emit("Loading profile")
            self._load_profile(ctx)

            self.progress.emit("Preparing library")
            self._load_library(ctx)

            self.progress.emit("Indexing titles for search")
            self._build_search_index(ctx)

            self.progress.emit("Reading your notes")
            self._load_tags(ctx)

            self.progress.emit("Opening your log")
            self._load_log(ctx)

            # Last, once every file it copies has been opened and checked by
            # its owner — and after the log, whose file is the one with the
            # most to lose.
            self.progress.emit("Backing up your data")
            self._backup(ctx)
        except Exception as exc:                      # pragma: no cover
            ctx.errors.append(f"boot step failed: {exc}")
        finally:
            self.finished.emit(ctx)

    # -------------------------------------------------------------- profile
    def _load_profile(self, ctx: AppContext):
        """Read ``profiles.json``, tolerating anything it finds there.

        The same posture as ``_probe_vlc``, and ``except Exception`` for the
        same reason it has one: the input is a file a human may have edited, so
        the ways it can fail are not knowable from here.  ``UserProfile.load``
        already catches its own; this is the belt to that pair of braces,
        because the cost of being wrong is the hang described in ``run``.

        The profile goes on the context either way -- a damaged one answers
        every accessor with an empty collection and refuses every write -- so no
        caller needs a null branch.
        """
        ctx.profile = self._profile
        if ctx.profile is None:
            return
        try:
            ctx.profile.load()
        except Exception as exc:
            ctx.errors.append(f"profile unavailable: {exc}")

    # ------------------------------------------------------------- library
    def _load_library(self, ctx: AppContext):
        """Find out whether Match has ever run.  Cheap, and deliberately so.

        This step used to be a bare ``msleep(150)`` standing in for work that
        did not exist yet.  What replaces it is a header read — a row count and
        a timestamp — because ``Library`` holds no connection to warm up and has
        nothing to cache (see its module docstring).  It stays on the boot
        thread all the same: it touches the disk, and the one rule about the
        splash is that nothing on the GUI thread may block it.

        An absent library is the ordinary state of a fresh install, not an
        error, so it is not appended to ``ctx.errors`` — ``open()`` swallows its
        own failures and answers ``is_available()`` False.  The belt is here for
        the same reason ``_load_profile`` has one: a step that raises without
        reaching ``run``'s ``finally`` would leave the splash up for ever.
        """
        ctx.library = self._library
        if ctx.library is None:
            return
        try:
            ctx.library.open()
        except Exception as exc:
            ctx.errors.append(f"library unavailable: {exc}")

    # -------------------------------------------------------- search index
    def _build_search_index(self, ctx: AppContext):
        """Give a library published before this feature a search index.

        **This is a migration, and after the first launch it does nothing.**
        ``ensure`` checks a stamp and returns 0; Match fills the table itself
        from now on, so the only libraries that reach real work here are ones
        built by an older Match. Measured on the live library: 13,848 names in
        2.5 seconds, against a splash that already holds for 1,400 ms.

        It is on this thread for the ordinary reason -- it touches the disk, and
        nothing on the GUI thread may block the splash -- and it re-opens the
        library afterwards for a specific one: ``Library.open`` has already run
        by now and recorded that the table was absent, so without the reload
        the first session after the migration would keep using the fallback
        search over an index that is sitting right there.

        ``ensure`` swallows its own failures; the belt is here for the same
        reason every other step has one.
        """
        library = ctx.library
        if library is None or not library.is_available():
            return
        try:
            from .local_data import search_names

            if search_names.ensure(library.matched_db(),
                                   library.data_dir() / "online_data.db"):
                library.open()
        except Exception as exc:
            ctx.errors.append(f"search index unavailable: {exc}")

    # ----------------------------------------------------------------- log
    def _load_log(self, ctx: AppContext):
        """Open both logs, creating either on its first run — §17.3.

        **After the profile, and that ordering is load-bearing.**  The log is
        per-account and the file has to hold a counter row for every account
        that exists, so this step reads the account list the previous one just
        produced.  It is also how an account made before the log existed
        acquires one: ``ensure_account`` is idempotent, so every boot quietly
        repairs the set rather than depending on the Swap Account screen having
        remembered.

        ``app/profile.py`` gains no knowledge of the log, and that is the point
        of doing it here: coupling them would make the profile import a module
        that imports SQLite for the sake of one call.
        """
        ctx.logs = self._logs
        if ctx.logs is None:
            return
        try:
            ctx.logs.open()
            if ctx.profile is not None:
                for account_id in ctx.profile.account_ids():
                    ctx.logs.ensure_account(account_id)
        except Exception as exc:                       # pragma: no cover
            ctx.errors.append(f"log unavailable: {exc}")

    # ---------------------------------------------------------------- tags
    def _load_tags(self, ctx: AppContext):
        """Open ``user_tag.db``, creating it if this is a first run.

        Creating on open is right for this file and wrong for the library: this
        one has no other author, nothing rebuilds it, and an empty one is the
        ordinary state of a fresh install rather than a failure to report.  The
        belt is here for ``_load_profile``'s reason — a step that raises
        without reaching ``run``'s ``finally`` leaves the splash up for ever.
        """
        ctx.tags = self._tags
        if ctx.tags is None:
            return
        try:
            ctx.tags.open()
        except Exception as exc:                       # pragma: no cover
            ctx.errors.append(f"tags unavailable: {exc}")

    # ------------------------------------------------------ preferences
    def _load_preferences(self, ctx: AppContext):
        """``preferences.json`` — the same posture as ``_load_profile``: it
        goes on the context whatever happened, and a damaged one refuses
        writes rather than being replaced."""
        ctx.preferences = self._preferences
        if ctx.preferences is None:
            return
        try:
            ctx.preferences.load()
        except Exception as exc:                      # pragma: no cover
            ctx.errors.append(f"preferences unavailable: {exc}")

    # ------------------------------------------------------------------ vlc
    @staticmethod
    def _probe_vlc(ctx: AppContext):
        """Import python-vlc and spin up an Instance, tolerating absence.

        A missing libVLC must never block the UI from opening -- it is
        recorded on the context and surfaced later instead.  Started with
        ``Preferences.vlc_args()`` (§11.9) — the base pair this always passed
        plus whatever the Playback screen chose.
        """
        args = (ctx.preferences.vlc_args() if ctx.preferences is not None
                else list(preferences_module.BASE_VLC_ARGS))
        instance, version, error = make_vlc_instance(args)
        ctx.vlc_instance = instance
        ctx.vlc_version = version
        ctx.vlc_available = instance is not None
        if error:
            ctx.errors.append(f"libVLC unavailable: {error}")

    # --------------------------------------------------------------- backup
    def _backup(self, ctx: AppContext):
        """§11.8 — one zip per launch into the chosen folder, ``backup_keep``
        deep.  No folder, no backup, no sentence; a folder that fails is a
        sentence on the context and never a failed boot."""
        prefs = ctx.preferences
        if prefs is None or not prefs.backup_folder:
            return
        try:
            target, _names = backup_module.make_backup(
                self._library.data_dir() if self._library is not None else None,
                prefs.backup_folder, prefs.backup_keep)
            prefs.note_backup(datetime.datetime.now().isoformat(timespec="minutes"))
            ctx.backup_note = str(target)
        except Exception as exc:
            ctx.backup_note = "Backup failed: %s" % exc
            ctx.errors.append(ctx.backup_note)


class BootController(QObject):
    """Owns the thread + worker pair and keeps them alive during boot."""

    progress = Signal(str)
    finished = Signal(object)

    def __init__(self, parent=None, profile_path=None, data_dir=None,
                 tags_path=None, log_path=None, preferences_path=None):
        super().__init__(parent)
        # Built HERE, on the GUI thread, so the profile's signal is delivered
        # to widgets normally for the life of the app.  The constructor reads
        # nothing -- see ``BootWorker.__init__`` and ``UserProfile``'s
        # docstring.  ``profile_path`` is the smoke test's seam, the same one
        # ``ManageDataWindow`` takes as ``data_dir``.
        from pathlib import Path

        from .library import Library
        from .preferences import Preferences
        from .profile import UserProfile
        from .user_log import WatchLogs
        from .user_tags import UserTags

        # Deliberately unparented: parented to this controller it would be
        # destroyed with it, and the settings window would be editing a deleted
        # object.  Its lifetime is the context's, which is the main window's.
        self.profile = UserProfile(profile_path)
        # ``data_dir`` is the library's half of the same seam.  Without it the
        # smoke test would render rails out of whatever the person running it
        # happens to own, and its assertions would pass by accident of their
        # disk.  ``None`` is the real folder.
        self.library = Library(data_dir)
        # ``tags_path`` is this file's third seam, and the smoke test needs it
        # for the reason the other two exist: without it a test run would write
        # claims into whatever library the person running it happens to own.
        self.tags = UserTags(tags_path)
        # The fourth, and the one with the most to lose: the two logs hold
        # every review the user has written.  ``log_path`` is the film log's;
        # the TV log sits beside it.
        self.logs = WatchLogs(log_path)
        # The fifth seam (§11.8, §11.9).  ``None`` is the real file; the smoke
        # test passes a sandbox so a run cannot rewrite the tester's playback
        # choices or back their data up somewhere they did not ask for.
        # **A test that passes ``data_dir`` and not this** would read the
        # real preferences and could back the real data folder up into the
        # real folder — so the default follows ``data_dir`` when one is given.
        if preferences_path is None and data_dir is not None:
            preferences_path = Path(data_dir) / "preferences.json"
        self.preferences = Preferences(preferences_path)
        self._thread = QThread(self)
        self._worker = BootWorker(self.profile, self.library, self.tags,
                                  self.logs,
                                  preferences=self.preferences)
        self._worker.moveToThread(self._thread)

        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self.progress)
        self._worker.finished.connect(self._on_finished)

    def start(self):
        self._thread.start()

    def _on_finished(self, ctx):
        self._thread.quit()
        self._thread.wait(2000)
        self.finished.emit(ctx)
