"""Truly — Ian's offline assistant — and the door Cinéma opens for her.

**What it is.**  A small HTTP server on ``127.0.0.1`` that speaks Truly's
connection contract (version 1.1, ``truly_connection = 1``): a health check,
a quit, and a short list of commands.  Truly finds it through
``truly-connection.toml``, which this module writes into Truly's
``connections\\cinema\\`` folder on the built app's first run.

**The list of commands is Ian's, and it is short on purpose.**  Read the watch
diary (never write it), read / add to / remove from the watchlist, and press
Scan, Probe or Match in Manage Data.  Anything else is a decision for Ian, not
for this file — add a row to ``ACTIONS`` only once he has said yes.

**The running copy does the work.**  Every profile write rewrites the whole of
``profiles.json`` (``main.acquire_single_instance``), so a second process
editing the files would silently undo the first.  Instead, Truly talks to the
one Cinéma that is running — the one Ian opened, or one she started with
``--truly-background`` — and every command runs on its GUI thread through
the same methods the pages use.  So the screen is never out of step with the
files: a watchlist add repaints Home the moment it lands, exactly like a
press of the ``+``.

**And the person is told.**  Whatever Truly changes, a strip along the
bottom of the window says so.  A finished Scan, Probe or Match that Truly
asked for does *not* reload the library under the person's feet while the
window is up: the strip asks, and *Refresh* is what reloads it.  With the
window hidden in the tray there is nobody to ask, so it reloads at once.

**Security.**  ``127.0.0.1`` only; every request must carry the secret in
``X-Truly-Secret`` (compared in constant time); a request with an ``Origin``
header — a web page — is refused, because Truly herself never sends one.
The secret is made the first time it is needed, on this PC, and kept in the
data folder; it is never in the source.
"""

from __future__ import annotations

import hmac
import json
import secrets
import sys
import threading
import traceback
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import theme

from .profile import MediaRef

# --------------------------------------------------------------- constants

#: The flag Truly starts us with.  No splash, no window, only the tray icon.
BACKGROUND_ARG = "--truly-background"
#: Our id in Truly's ``connections`` folder and in her notice URL.
CONNECTION_ID = "cinema"
#: The port Truly reaches us on.  Beside the Remote's 49760/61, same block.
PORT = 49770
#: Truly's own port, for notices (section 5 of her guide).
TRULY_NOTICE_URL = ("http://127.0.0.1:7342/v1/connections/%s/notice"
                    % CONNECTION_ID)
SECRET_HEADER = "X-Truly-Secret"
SECRET_FILE = "truly_secret.txt"
MAX_BODY = 64 * 1024
#: Truly's limits on what we send back.
SUMMARY_MAX = 200
OUTPUT_MAX = 20000

#: The command list, exactly as it goes into ``truly-connection.toml``.
#: ``effect`` is look | make | change | remove — Truly asks Ian before a
#: ``change`` (until he says "always") and before every ``remove``.
ACTIONS = (
    {"name": "read_watch_log",
     "description": "Reads Ian's watch diary (the Log page): what he watched, "
                    "his stars, how many times, and his notes. Read only.",
     "effect": "look", "timeout_s": 10,
     "args": {"search": ("text", False, "part of a title to look for; leave "
                                       "out for the most recent entries"),
              "limit": ("number", False, "how many entries at most "
                                         "(default 30)")}},
    {"name": "list_watchlist",
     "description": "Lists the films and shows on Ian's watchlist, newest "
                    "first.",
     "effect": "look", "timeout_s": 10, "args": {}},
    {"name": "add_to_watchlist",
     "description": "Adds a film or show from Ian's library to his "
                    "watchlist.",
     "effect": "make", "timeout_s": 10,
     "args": {"title": ("text", True, "the film or show's title"),
              "year": ("number", False, "its year, if there are several "
                                        "with that title")}},
    {"name": "remove_from_watchlist",
     "description": "Takes a film or show off Ian's watchlist.",
     "effect": "remove", "timeout_s": 10,
     "args": {"title": ("text", True, "the title as it is on the "
                                      "watchlist"),
              "year": ("number", False, "its year, if there are several "
                                        "with that title")}},
    {"name": "scan_library",
     "description": "Presses Scan in Manage Data: looks through Ian's media "
                    "folders for new, moved or missing files. Runs in the "
                    "background and tells Truly when it is done.",
     "effect": "change", "timeout_s": 10, "args": {}},
    {"name": "probe_library",
     "description": "Presses Probe in Manage Data: reads each file's length, "
                    "resolution and HDR. Runs in the background and tells "
                    "Truly when it is done.",
     "effect": "change", "timeout_s": 10, "args": {}},
    {"name": "match_library",
     "description": "Presses Match in Manage Data: works out which film or "
                    "show each file is and rebuilds the library. Runs in the "
                    "background and tells Truly when it is done.",
     "effect": "change", "timeout_s": 10, "args": {}},
)
ACTION_NAMES = frozenset(a["name"] for a in ACTIONS)

NOTICES = (
    {"name": "job_finished",
     "description": "A Scan, Probe or Match that Truly started has finished."},
)

STAGE_FOR_ACTION = {"scan_library": "scan", "probe_library": "probe",
                    "match_library": "match"}


# ----------------------------------------------------------- the secret

def load_or_make_secret(root) -> str:
    """The secret, made on this PC the first time it is asked for.

    32 letters and digits from ``secrets`` — never shipped, never the same on
    two machines.  Kept in the data folder beside ``preferences.json``."""
    path = Path(root) / SECRET_FILE
    try:
        text = path.read_text(encoding="utf-8").strip()
        if len(text) >= 24:
            return text
    except OSError:
        pass
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    text = "".join(secrets.choice(alphabet) for _ in range(32))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
    return text


# ---------------------------------------------------- the connection file

def _q(text: str) -> str:
    """A TOML basic string.  JSON's escaping is a subset TOML accepts."""
    return json.dumps(str(text), ensure_ascii=False)


def connection_toml(secret: str, start: str | None, port: int = PORT) -> str:
    """``truly-connection.toml``, from ``ACTIONS``.

    **No ``version`` line, on purpose**: Truly switches a connection off
    whenever its file changes, so a version that moved with every build would
    make Ian re-approve Cinéma after every update."""
    lines = [
        "# Written by Cinéma. Truly reads this to know what she may do in",
        "# Cinéma. If it changes, Truly asks Ian to approve it again.",
        "truly_connection = 1",
        "",
        "id = %s" % _q(CONNECTION_ID),
        "name = %s" % _q("Cinéma"),
        "description = %s" % _q(
            "Ian's film and TV player. Truly can read his watch diary, look "
            "after his watchlist, and run Scan, Probe and Match on his "
            "library."),
        "maker = %s" % _q("Cinéma"),
        "secret = %s" % _q(secret),
        "uses_internet = false",
        "",
        "[reach]",
        'kind = "http"',
        "url = %s" % _q("http://127.0.0.1:%d" % port),
    ]
    if start:
        lines += [
            "start = %s" % _q(Path(start).as_posix()),
            "start_args = [%s]" % _q(BACKGROUND_ARG),
            "start_wait_s = 45",
            "close_after_idle_s = 120",
        ]
    for a in ACTIONS:
        lines += ["", "[[actions]]",
                  "name = %s" % _q(a["name"]),
                  "description = %s" % _q(a["description"]),
                  "effect = %s" % _q(a["effect"]),
                  "timeout_s = %d" % a["timeout_s"]]
        for arg, (kind, required, hint) in a["args"].items():
            lines += ["[actions.args.%s]" % arg,
                      "type = %s" % _q(kind),
                      "required = %s" % ("true" if required else "false"),
                      "help = %s" % _q(hint)]
    for n in NOTICES:
        lines += ["", "[[notices]]",
                  "name = %s" % _q(n["name"]),
                  "description = %s" % _q(n["description"])]
    return "\n".join(lines) + "\n"


def default_truly_root() -> Path:
    return Path.home() / "Documents" / "Claude" / "Projects" / "Truly"


def write_connection_file(secret: str, start: str | None,
                          truly_root=None) -> Path | None:
    """Put ``connections\\cinema\\truly-connection.toml`` in Truly's folder.

    Only when Truly is installed (her folder exists) and only when the text
    would change — rewriting an identical file would still look like a
    change to anything watching the folder.  Returns the path when it is in
    place, ``None`` when there is no Truly to write for."""
    root = Path(truly_root) if truly_root is not None else default_truly_root()
    if not root.is_dir():
        return None
    path = root / "connections" / CONNECTION_ID / "truly-connection.toml"
    text = connection_toml(secret, start)
    try:
        if path.read_text(encoding="utf-8") == text:
            return path
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# --------------------------------------------------------------- helpers

class TrulyError(Exception):
    """A command that could not be done, in words for a person."""


class _Call:
    __slots__ = ("fn", "result", "error")

    def __init__(self, fn):
        self.fn = fn
        self.result = None
        self.error = None


def _norm(text: str) -> str:
    try:
        from .local_data.match.parse import normalise
        return normalise(text or "")
    except Exception:                                # pragma: no cover
        return " ".join((text or "").lower().split())


def _year_arg(args: dict):
    raw = args.get("year")
    if raw in (None, ""):
        return None
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        raise TrulyError("the year should be a number, like 1995")


def _label(item, fallback: str = "") -> str:
    title = (getattr(item, "title_text", "") or fallback or "").strip()
    year = getattr(item, "year", None)
    return "%s (%d)" % (title, year) if year else title


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


# ---------------------------------------------------------------- server

class TrulyServer(QObject):
    """Truly's door into the running Cinéma.  Built by the boot, after the
    main window, because every command is answered by the window's stores."""

    #: (message, needs_refresh).  The main window shows it on its strip.
    changed = Signal(str, bool)
    _invoke = Signal(object)

    def __init__(self, window, secret: str, started_by_truly: bool = False,
                 parent=None):
        super().__init__(parent)
        self._window = window
        self._secret = secret
        #: Started with ``--truly-background``.  Only then may Truly close us,
        #: and only until Ian opens the window himself (``_taken_over``).
        self._started_by_truly = bool(started_by_truly)
        self._taken_over = bool(window.isVisible())
        self._quit_when_idle = False
        self._closing = False
        self._httpd = None
        self._thread = None
        self.error = ""
        #: The stage Truly asked for and is still running, or "".
        self._truly_stage = ""
        self._manage_hooked = False
        self._invoke.connect(self._on_gui, Qt.BlockingQueuedConnection)
        window.installEventFilter(self)

    # --------------------------------------------------------- lifetime
    def start(self, port: int = PORT) -> bool:
        try:
            self._httpd = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
        except OSError as exc:
            self.error = "port %d unavailable — %s" % (port, exc)
            self._httpd = None
            return False
        self._httpd.daemon_threads = True
        self._httpd.truly = self
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        name="truly", daemon=True)
        self._thread.start()
        return True

    def port(self) -> int:
        return self._httpd.server_address[1] if self._httpd else 0

    def close(self):
        self._closing = True
        httpd, self._httpd = self._httpd, None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:                        # pragma: no cover
                pass

    def eventFilter(self, obj, event):
        # The window shown at all — a tray click, a second launch — makes
        # this Ian's session, and Truly no longer closes it.
        if obj is self._window and event.type() == QEvent.Show:
            self._taken_over = True
        return False

    def secret_ok(self, given: str) -> bool:
        return bool(given) and hmac.compare_digest(
            given.encode("utf-8"), self._secret.encode("utf-8"))

    # ---------------------------------------------------------- marshal
    @Slot(object)
    def _on_gui(self, call):
        try:
            call.result = call.fn()
        except BaseException as exc:             # noqa: BLE001 — carried back
            call.error = exc

    def on_gui(self, fn):
        if self._closing:
            raise TrulyError("Cinéma is closing")
        call = _Call(fn)
        self._invoke.emit(call)
        if call.error is not None:
            raise call.error
        return call.result

    # ------------------------------------------------------------- stores
    @property
    def w(self):
        return self._window

    def _account(self) -> str:
        profile = getattr(self.w, "profile", None)
        return profile.live_account_id() if profile is not None else ""

    # -------------------------------------------------------------- run
    def run_action(self, name: str, args: dict) -> dict:
        """One command → ``{"ok", "summary", "output"}``.  Request thread."""
        if name not in ACTION_NAMES:
            raise TrulyError("Cinéma has no command called %r" % name)
        fn = getattr(self, "_act_" + name)
        summary, output = self.on_gui(lambda: fn(args or {}))
        return {"ok": True, "summary": _clip(summary, SUMMARY_MAX),
                "output": _clip(output, OUTPUT_MAX)}

    # look ----------------------------------------------------------------
    def _act_read_watch_log(self, args):
        """Films and TV shows are two diaries, so they are read as two lists
        under two headings and never counted together."""
        logs = getattr(self.w, "logs", None)
        account = self._account()
        if logs is None or not account:
            raise TrulyError("the watch diary isn't available right now")
        try:
            limit = int(float(args.get("limit") or 30))
        except (TypeError, ValueError):
            raise TrulyError("limit should be a number")
        limit = max(1, min(limit, 300))
        shown, parts = 0, []
        for log, name in ((logs.films, "film"), (logs.tv, "TV")):
            n, text = self._read_diary(log, name, account, args, limit)
            shown += n
            parts.append(text)
        return ("Read %d diary entr%s" % (shown, "y" if shown == 1 else "ies")
                if shown else "Nothing found in the watch diary",
                "\n\n".join(parts))

    def _read_diary(self, log, name, account, args, limit):
        """``(entries listed, text)`` for one of the two."""
        entries = sorted(log.entries(account), key=lambda e: e.log_index,
                         reverse=True)
        search = _norm(str(args.get("search") or ""))
        if search:
            entries = [e for e in entries if search in _norm(e.media_title)]
        total = log.entry_count(account)
        if not entries:
            return 0, ("No %s diary entries match %r. That diary has %d "
                       "entries." % (name, args.get("search"), total)
                       if search else "The %s diary is empty." % name)
        library = getattr(self.w, "library", None)
        items = {}
        if library is not None:
            refs = [MediaRef(media_id=e.media_id, media_title=e.media_title)
                    for e in entries[:limit] if not e.is_manual]
            for item in library.hydrate_all(refs) if refs else ():
                if item is not None:
                    items[item.media_id] = item
        lines = []
        for e in entries[:limit]:
            item = items.get(e.media_id)
            year = e.manual_year if e.is_manual else getattr(item, "year", None)
            title = e.media_title or getattr(item, "title_text", "") or "?"
            parts = ["#%d %s%s" % (e.log_index, title,
                                    " (%d)" % year if year else "")]
            if e.star_halves:
                parts.append("%s stars" % e.stars_text())
            if e.enjoyment_score is not None:
                parts.append("enjoyment %s" % e.enjoyment_score)
            if e.watch_count and e.watch_count > 1:
                parts.append("watched %d times" % e.watch_count)
            if (e.log_text or "").strip():
                parts.append("note: %s" % " ".join(e.log_text.split()))
            lines.append(" · ".join(parts))
        head = ("%d %s diary entr%s match %r (showing %d, newest first):"
                % (len(entries), name, "y" if len(entries) == 1 else "ies",
                   args.get("search"), len(lines)) if search else
                "%s diary: %d entries in all, %d rewatched. The %d most "
                "recent:" % (name[0].upper() + name[1:], total,
                             log.rewatch_count(account), len(lines)))
        return len(lines), head + "\n" + "\n".join(lines)

    def _watchlist_items(self):
        profile = getattr(self.w, "profile", None)
        if profile is None:
            raise TrulyError("Ian's profile isn't available right now")
        refs = list(profile.watchlist())
        library = getattr(self.w, "library", None)
        items = (library.hydrate_all(refs) if library is not None and refs
                 else [None] * len(refs))
        return list(zip(refs, items))

    def _act_list_watchlist(self, args):
        pairs = self._watchlist_items()
        if not pairs:
            return "The watchlist is empty", "Ian's watchlist is empty."
        lines = [_label(item, ref.media_title) or ref.media_id
                 for ref, item in pairs]
        return ("Watchlist has %d title%s" % (len(lines),
                                             "" if len(lines) == 1 else "s"),
                "Ian's watchlist, newest first:\n" + "\n".join(
                    "- " + line for line in lines))

    # make / remove -------------------------------------------------------
    def _pick(self, candidates, title: str, year, where: str):
        """One candidate out of ``(label, media_id, item_title, item_year)``,
        or a question back to Truly."""
        if year is not None:
            candidates = [c for c in candidates if c[3] == year]
        exact = [c for c in candidates if _norm(c[2]) == _norm(title)]
        pool = exact or candidates
        if not pool:
            raise TrulyError("I couldn't find %r%s %s." % (
                title, " from %d" % year if year else "", where))
        if len(pool) > 1:
            raise TrulyError("More than one title fits %r: %s. Which one "
                             "(give the year)?" % (title, "; ".join(
                                 c[0] for c in pool[:8])))
        return pool[0]

    def _act_add_to_watchlist(self, args):
        title = str(args.get("title") or "").strip()
        if not title:
            raise TrulyError("tell me which title to add")
        year = _year_arg(args)
        home = getattr(self.w, "home_page", None)
        found = home.suggest_for_watchlist(title) if home is not None else ()
        candidates = [(_label(i), i.media_id, i.title_text, i.year)
                      for i in found]
        label, media_id, _t, _y = self._pick(candidates, title, year,
                                             "in Ian's library")
        profile = self.w.profile
        if profile.in_watchlist(media_id):
            return ("Already on the watchlist",
                    "%s was already on Ian's watchlist; nothing changed."
                    % label)
        self.w.add_to_watchlist(media_id)
        if not profile.in_watchlist(media_id):
            raise TrulyError("Cinéma couldn't save the watchlist just now")
        message = "Truly added %s to your watchlist." % label
        self.changed.emit(message, False)
        return ("Added %s to the watchlist" % label,
                "Added %s to Ian's watchlist. To undo, remove it from the "
                "watchlist again." % label)

    def _act_remove_from_watchlist(self, args):
        title = str(args.get("title") or "").strip()
        if not title:
            raise TrulyError("tell me which title to remove")
        year = _year_arg(args)
        candidates = []
        for ref, item in self._watchlist_items():
            name = getattr(item, "title_text", "") or ref.media_title
            candidates.append((_label(item, ref.media_title), ref.media_id,
                               name, getattr(item, "year", None)))
        # Loose match too: a part of the title is enough when it is unique.
        hits = [c for c in candidates if _norm(title) in _norm(c[2])]
        label, media_id, _t, _y = self._pick(hits, title, year,
                                             "on Ian's watchlist")
        self.w.remove_from_watchlist(media_id)
        if self.w.profile.in_watchlist(media_id):
            raise TrulyError("Cinéma couldn't save the watchlist just now")
        self.changed.emit("Truly took %s off your watchlist." % label, False)
        return ("Removed %s from the watchlist" % label,
                "Took %s off Ian's watchlist. To undo, add it again." % label)

    # change: the three stages -------------------------------------------
    def _manage(self):
        manage = self.w.manage_data()
        if not self._manage_hooked:
            manage.local_job.finished.connect(self._on_stage_finished)
            self._manage_hooked = True
        return manage

    def _run_stage(self, stage: str):
        manage = self._manage()
        label = stage.capitalize()
        if manage.local_job.busy or manage.online_job.busy:
            running = (manage.local_job.stage.capitalize()
                       if manage.local_job.busy else "Fetch Catalogue")
            raise TrulyError("%s is already running. Cinéma does one data job "
                             "at a time; try again when it's done." % running)
        ok, why = manage._stage_available(stage)
        if not ok:
            raise TrulyError(why)
        manage.run_stage(stage)
        if not manage.local_job.busy:
            raise TrulyError("%s couldn't start. Manage Data in Cinéma's "
                             "settings says why." % label)
        self._truly_stage = stage
        return ("Started %s" % label,
                "Started %s in Cinéma. It runs in the background; Cinéma "
                "will send a notice when it's done. It can be cancelled from "
                "Settings → Manage Data." % label)

    def _act_scan_library(self, args):
        return self._run_stage("scan")

    def _act_probe_library(self, args):
        return self._run_stage("probe")

    def _act_match_library(self, args):
        return self._run_stage("match")

    def owns_pending_reload(self) -> str:
        """The stage that just finished, if Truly asked for it, else "" —
        asked by ``MainWindow.on_library_changed`` to decide between
        reloading and asking first."""
        return self._truly_stage

    def _on_stage_finished(self, ok: bool, summary: str):
        stage, self._truly_stage = self._truly_stage, ""
        if stage:
            label = stage.capitalize()
            text = ("%s finished. %s" % (label, summary or "") if ok
                    else "%s didn't finish. %s" % (label, summary or ""))
            self.send_notice("job_finished", text.strip())
        if self._quit_when_idle:
            QTimer.singleShot(0, self._quit_if_allowed)

    # ------------------------------------------------------------- quit
    def request_quit(self) -> dict:
        """``POST /truly/v1/quit``.  GUI thread."""
        if not self._started_by_truly or self._taken_over:
            return {"ok": False,
                    "error": "Ian is using Cinéma himself, so it stays open."}
        manage = getattr(self.w, "_manage_data_window", None)
        busy = manage is not None and (manage.local_job.busy
                                       or manage.online_job.busy)
        if busy:
            self._quit_when_idle = True
            return {"ok": True, "summary": "Closing after the current job",
                    "output": "Cinéma is busy with a data job and will close "
                              "itself when it finishes."}
        QTimer.singleShot(300, self._quit_if_allowed)
        return {"ok": True}

    def _quit_if_allowed(self):
        if self._started_by_truly and not self._taken_over:
            self.w.quit()

    # ----------------------------------------------------------- notices
    def send_notice(self, name: str, message: str):
        """Tell Truly something, from a thread of its own.  If she isn't
        running the notice is dropped — her guide's rule."""
        body = json.dumps({"name": name,
                           "message": _clip(message, 500)}).encode("utf-8")
        secret = self._secret

        def post():
            try:
                req = urllib.request.Request(
                    TRULY_NOTICE_URL, data=body, method="POST",
                    headers={"Content-Type": "application/json",
                             SECRET_HEADER: secret})
                # No proxy: this never leaves the PC.
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({}))
                opener.open(req, timeout=5).close()
            except Exception:
                pass
        threading.Thread(target=post, name="truly-notice", daemon=True).start()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Cinema-Truly/1"
    timeout = 30

    def log_message(self, fmt, *args):            # noqa: D401 — silenced
        return

    def _json(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise TrulyError("that request is too large")
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise TrulyError("that request wasn't valid JSON")
        return data if isinstance(data, dict) else {}

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method: str):
        server: TrulyServer = self.server.truly
        try:
            # A web page carries an Origin; Truly never does.
            if self.headers.get("Origin"):
                return self._json(403, {"ok": False,
                                        "error": "not from a web page"})
            if not server.secret_ok(self.headers.get(SECRET_HEADER) or ""):
                return self._json(403, {"ok": False, "error": "wrong secret"})
            segs = [s for s in self.path.split("?")[0].split("/") if s]
            if segs[:2] != ["truly", "v1"]:
                return self._json(404, {"ok": False,
                                        "error": "no such endpoint"})
            rest = segs[2:]
            if method == "GET" and rest == ["health"]:
                return self._json(200, {"ok": True})
            if method == "POST" and rest == ["quit"]:
                self._read_json()
                return self._json(200, server.on_gui(server.request_quit))
            if method == "POST" and len(rest) == 2 and rest[0] == "actions":
                body = self._read_json()
                args = body.get("args") or {}
                if not isinstance(args, dict):
                    raise TrulyError("args should be an object")
                return self._json(200, server.run_action(rest[1], args))
            return self._json(404, {"ok": False, "error": "no such endpoint"})
        except TrulyError as exc:
            return self._json(200, {"ok": False, "error": str(exc)})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:                  # noqa: BLE001 — reported
            traceback.print_exc()
            try:
                return self._json(200, {"ok": False,
                                        "error": "Cinéma hit a problem: %s"
                                                 % exc})
            except Exception:
                return


class TrulyStrip(QWidget):
    """The line along the bottom of the main window that says what Truly
    did, and — after a Scan, Probe or Match she ran — asks to refresh.

    Not a box: §4 spends the one rectangle on the tile thumbnail, so this is
    a ground under an accent rule, like the Manage Data readout's rule."""

    refresh_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        from .widgets import TextAction
        self._lines: list[str] = []
        self._needs_refresh = False
        self.refresh_action = TextAction("Refresh", self)
        self.dismiss_action = TextAction("OK", self)
        self.refresh_action.clicked.connect(self._refresh)
        self.dismiss_action.clicked.connect(self.dismiss)
        self.hide()

    def text(self) -> str:
        return self._lines[-1] if self._lines else ""

    def needs_refresh(self) -> bool:
        return self._needs_refresh

    def add(self, message: str, needs_refresh: bool):
        self._lines.append(message)
        self._lines = self._lines[-20:]
        self._needs_refresh = self._needs_refresh or bool(needs_refresh)
        self.refresh_action.setVisible(self._needs_refresh)
        self.dismiss_action.set_label("Later" if self._needs_refresh else "OK")
        self.place()
        self.show()
        self.raise_()
        self.update()

    def _refresh(self):
        self._needs_refresh = False
        self.dismiss()
        self.refresh_requested.emit()

    def dismiss(self):
        self._lines = []
        self.hide()

    def place(self):
        parent = self.parentWidget()
        if parent is None:
            return
        h = 44
        self.setGeometry(0, parent.height() - h, parent.width(), h)
        x = self.width() - theme.SP_PAGE
        for action in (self.dismiss_action, self.refresh_action):
            if not action.isHidden():
                x -= action.width()
                action.move(x, (h - action.height()) // 2 + 1)
                x -= theme.SP_L

    def paintEvent(self, event):
        from .widgets import draw_text
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(theme.SURFACE_DEEP))
        p.setPen(QPen(QColor(theme.ACCENT_BASE), 1))
        p.drawLine(QPointF(0, 0.5), QPointF(self.width(), 0.5))
        more = len(self._lines) - 1
        text = self.text() + ("  (+%d more)" % more if more > 0 else "")
        right = self.refresh_action.x() if not self.refresh_action.isHidden() \
            else self.dismiss_action.x()
        draw_text(p, QRectF(theme.SP_PAGE, 0,
                            max(0, right - theme.SP_PAGE - theme.SP_L),
                            self.height()),
                  text, theme.T_BODY, theme.TEXT_PRIMARY, elide=True)
        p.end()


def start_path() -> str | None:
    """What Truly runs to start us: the built ``Cinema.exe``.  From source
    there is nothing stable to name, so no ``start`` (use-while-open only)."""
    from .frozen import FROZEN
    return sys.executable if FROZEN else None
