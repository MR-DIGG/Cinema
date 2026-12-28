"""The Remote — how a second screen on the house LAN uses this Cinéma.

**What it is.**  A small HTTP server that answers, in JSON, every question the
two pages and the log page ask of the app's data, plus the pictures and the
films themselves.  The client is *Remote Cinéma*, a Windward OS program that
owns no library, no log and no files: it draws what this server sends and
sends back what the person pressed.  Everything §10.4 says about the desktop
holds one machine further away — the client repaints from the store's change
event, never from its own click, and the store is here.

**Why the brain stays on this side.**  The row model, the search ladder, the
Hide rules, the resume arithmetic and the log's ordinals are all decided in
``Library``, ``RailPool``, ``UserProfile`` and ``UserLog``.  A client that
re-derived any of them would drift from the desktop the first time one of
them changed, so every endpoint here calls the same method the Qt page calls
and serialises what comes back.  The remote is a renderer.

**Every read and write of user data runs on the GUI thread.**  ``UserProfile``,
``UserLog`` and ``UserTags`` are ``QObject``s whose in-memory state has no
lock, and their signals are what repaint the desktop; a request thread that
touched them directly would race the pages and emit into the wrong thread.
So a handler thread hands its work to ``_on_gui`` through a
``BlockingQueuedConnection`` and waits — the desktop UI does the work, the
desktop UI updates, and the remote sees exactly what the desktop shows.  Only
bytes — stills, subtitles, the film — are served off the request thread.

**Discovery is probe/response, the Bridge's pattern in reverse.**  The remote
broadcasts ``CINEMA-REMOTE-PROBE/1`` to the beacon port and a raised server
answers with its name and port; a lowered server is silent and nothing is
ever broadcast unprompted.  This is what keeps this PC's DHCP address from
being something the owner has to type.

**Pairing before anything.**  Raising mints a six-digit code shown on the
Remote screen (§11.10).  ``POST /pair`` trades that code for a long random
token whose SHA-256 is what ``preferences.json`` stores, so the file is not
itself a key.  Every other endpoint demands the token — in a header, or in the
query string for the ``<img>``, ``<video>`` and ``<track>`` elements that
cannot set one.  Eight bad codes and the server lowers itself.

**The film reaches the remote three ways, and the file decides which.**
``direct`` streams the bytes as they are, with Range support, when the
container and codecs are ones a WebKit ``<video>`` will take unhelped (an
MP4 holding 8-bit H.264 at 1080p or under, with one AAC track).  ``remux``
rewraps the same streams into fragmented MP4 through ffmpeg with no decoding —
the Matroska case.  ``transcode`` re-encodes to 1080p H.264 + stereo AAC —
HEVC, AV1, 10-bit, 4K.  The T470 decodes in software and 1080p H.264 is the
ceiling it is comfortable at (the reason the remote is "1080p only"), and
ffmpeg is already a dependency of ``stills.py``, so nothing new is installed.
A seek on the two ffmpeg paths is a fresh stream at ``?t=``; the client keeps
the clock.

Transport is the standard library's ``ThreadingHTTPServer`` — one thread per
connection, no framework.  Six JSON endpoints and four byte endpoints do not
need one, and a dependency this app has to carry on every machine is a
decision §14 makes rarely.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from PySide6.QtCore import QObject, Qt, Signal, Slot

from . import stills, theme, user_tags
from .library import (RUNTIME_BANDS, LibraryQuery, decade_label,
                      decade_value, wash_index_for)
from .profile import MediaRef
from .rail_pool import RailPool

# --------------------------------------------------------------- constants

#: The wire.  Bump on a breaking change; the client refuses a server whose
#: number it does not know rather than guessing.
WIRE_VERSION = 1
#: The TCP port the film crosses on.  49760/61, beside the Bridge's 49750/51
#: — the same private block, so the house firewall rule reads as one family.
DEFAULT_PORT = 49760
BEACON_PORT = 49761
#: What the remote broadcasts.  Anything else on the port is ignored.
PROBE = b"CINEMA-REMOTE-PROBE/1"
REPLY_HEAD = b"CINEMA-REMOTE/1 "
#: Header the token rides in; ``?token=`` is the same thing for elements.
TOKEN_HEADER = "X-Cinema-Token"
#: Bad pairing codes tolerated in one raised session before the server
#: lowers itself — the Bridge's number, for the Bridge's reason.
MAX_PAIR_FAILURES = 8
PAIR_FAIL_DELAY_S = 0.7
#: Request-head and JSON-body caps.  Our own client sends a few hundred bytes.
MAX_JSON_BODY = 64 * 1024
#: Streaming chunk for bytes going out.
CHUNK = 256 * 1024
#: How long the film's socket may go UNREAD before the stream is cut.  A
#: remote that pauses stops reading once the element's buffer is full, and
#: the request timeout (``_Handler.timeout``, 30 s) used to do the cutting
#: — after which the element played out its buffer and the client took the
#: end of the bytes for the end of the FILM: it posted ``/entry-finished``,
#: which wiped the resume point, and closed (audit 2026-09-06, third
#: session).  This is the contract now: a screen that has not taken a byte
#: for a minute is cut and its ffmpeg released; the remote re-opens at its
#: own clock when it resumes, and never reads a cut as the credits.
STREAM_IDLE_S = 60.0
#: The ceiling the remote is built for — §11.10 "1080p only".  Anything taller
#: is scaled down on the transcode path; anything at or under it that is
#: already H.264 is passed through untouched.
STREAM_MAX_H = 1080
STREAM_MAX_W = 1920
#: The lowest ceiling a remote may ask for with ``h=`` — anything under
#: this is a typo, not a screen, and is ignored.
STREAM_MIN_H = 480
#: The encoder for the transcode path.  ``libx264`` is the one every ffmpeg
#: build carries; a hand-edited ``remote.encoder`` in ``preferences.json``
#: swaps in a hardware one (``h264_nvenc``, ``h264_qsv``, ``h264_amf``).
DEFAULT_ENCODER = "libx264"
#: Codec sets the browser takes as they are.  Everything else transcodes.
DIRECT_VIDEO = ("h264",)
DIRECT_AUDIO = ("aac", "mp3")
DIRECT_CONTAINERS = ("mp4", "mov", "m4v")
#: Subtitle codecs ffmpeg can turn into WebVTT text.  Bitmap subtitles (PGS,
#: VobSub) cannot become text without OCR and are not offered.
TEXT_SUBTITLES = ("subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text")
#: Where extracted subtitle tracks are cached, beside the stills.
REMOTE_CACHE_DIR = "remote_cache"
#: Still names the byte endpoint will serve — the three prefixes §3 lists.
_STILL_NAME = ("tile_", "at_")


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M", time.localtime())


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def local_addresses() -> list[str]:
    """Every IPv4 this machine answers on, loopback excluded.  Printed on
    the Remote screen so the owner can type one if discovery is blocked."""
    seen = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None,
                                       socket.AF_INET):
            addr = info[4][0]
            if not addr.startswith("127.") and addr not in seen:
                seen.append(addr)
    except OSError:
        pass
    # The routing trick: a UDP socket "connected" to a public address tells
    # us which interface would carry it, without sending anything.
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))
            addr = s.getsockname()[0]
            if addr and not addr.startswith("127.") and addr not in seen:
                seen.insert(0, addr)
        finally:
            s.close()
    except OSError:
        pass
    return seen


# ------------------------------------------------------------ wire shapes

def item_json(item) -> dict | None:
    if item is None:
        return None
    return {
        "media_id": item.media_id,
        "media_kind": item.media_kind,
        "title_text": item.title_text,
        "meta_text": item.meta_text,
        "wash_index": int(item.wash_index),
        "year": item.year,
        "runtime_min": item.runtime_min,
        "season_count": int(item.season_count or 0),
        "episode_count": int(item.episode_count or 0),
        "has_4k_copy": bool(item.has_4k_copy),
        "is_adult": bool(item.is_adult),
        "owned": bool(getattr(item, "owned", True)),
    }


def rail_json(rail, progress=None) -> dict:
    spec = rail.spec
    out = {
        "key": spec.rail_key,
        "title": spec.rail_title,
        "kind": spec.rail_kind,
        "value": spec.rail_value,
        "head_title": rail.head_title,
        "total": int(rail.total),
        "capped": bool(rail.is_capped),
        "floored": bool(spec.floored),
        "items": [item_json(i) for i in rail.items],
    }
    if progress is not None:
        out["progress"] = list(progress)
    return out


def ref_json(ref) -> dict | None:
    if ref is None:
        return None
    return {
        "media_id": ref.media_id,
        "media_title": ref.media_title,
        "wash_index": int(ref.wash_index or 0),
        "still_at_s": ref.still_at_s,
    }


def entry_json(entry) -> dict:
    return {
        "file_id": int(entry.file_id),
        "duration_s": entry.duration_s,
        "file_role": entry.file_role,
        "season_number": entry.season_number,
        "episode_number": entry.episode_number,
        "part_number": entry.part_number,
        "episode_text": entry.episode_text(),
        "probe_signature": entry.probe_signature,
        "frame_width": int(entry.frame_width or 0),
        "frame_height": int(entry.frame_height or 0),
    }


def log_entry_json(e) -> dict | None:
    if e is None:
        return None
    return {
        "account_id": e.account_id,
        "media_id": e.media_id,
        "log_index": int(e.log_index),
        "media_title": e.media_title,
        "log_text": e.log_text,
        "star_halves": e.star_halves,
        "enjoyment_score": e.enjoyment_score,
        "watch_count": int(e.watch_count),
        "is_manual": bool(e.is_manual),
        "manual_year": e.manual_year,
    }


class RemoteError(Exception):
    """An answer the client should hear as a status and a sentence."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = int(status)
        self.message = str(message)


# ------------------------------------------------------- the GUI marshal

class _Call:
    __slots__ = ("fn", "result", "error")

    def __init__(self, fn):
        self.fn = fn
        self.result = None
        self.error = None


# ================================================================= server

class RemoteServer(QObject):
    """Window 2's LAN face.  Built by ``MainWindow``, raised by the Remote
    screen (§11.10), lowered by it or by ``closeEvent``.

    Holds no user data of its own.  What it holds is the listening socket,
    the pairing code, the failure counter, the revision counters the event
    stream sends, and one ``StripCutter`` for whichever band the remote has
    open — the desktop's band has its own and the two must not share a run.
    """

    #: Raised, lowered, paired, revoked, failed — the Remote screen repaints.
    state_changed = Signal()
    #: The marshal.  Connected to ``_on_gui`` with a blocking queued
    #: connection so a request thread's emit returns with the answer.
    _invoke = Signal(object)

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self._window = window
        self._httpd = None
        self._beacon = None
        self._threads = []
        self._generation = 0
        self._code = ""
        self._failures = 0
        self._error = ""
        self._closing = False
        self._addresses: list[str] = []
        #: "" while the beacon answers probes; the bind error's sentence when
        #: it could not (a second Cinéma on this PC, a firewall) — HTTP by
        #: typed address still works, and the Remote screen can say so.
        self._beacon_error = ""
        self._lock = threading.Lock()
        #: Revision counters, one per store.  The event stream sends the
        #: whole dict whenever any of them moves; the client re-reads what it
        #: shows.  Coarse on purpose — the desktop repaints whole pages from
        #: the same four signals.
        self._revs = {"profile": 0, "log": 0, "tags": 0, "library": 0,
                      "stills": 0}
        self._rev_cv = threading.Condition()
        self._invoke.connect(self._on_gui, Qt.BlockingQueuedConnection)
        self._strip_cutter = None
        self._strip_key = None
        self._strip_slots = {}
        self._connect_stores()

    # --------------------------------------------------------------- stores
    def _connect_stores(self):
        w = self._window
        profile = getattr(w, "profile", None)
        if profile is not None:
            profile.profile_changed.connect(lambda: self._bump("profile"))
        logs = getattr(w, "logs", None)
        if logs is not None:
            logs.log_changed.connect(lambda: self._bump("log"))
        tags = getattr(w, "tags", None)
        if tags is not None:
            tags.tags_changed.connect(lambda _n="": self._bump("tags"))
        library = getattr(w, "library", None)
        if library is not None:
            library.library_changed.connect(lambda: self._bump("library"))
        queue = getattr(w, "picture_queue", None)
        if queue is not None:
            queue.picture_ready.connect(lambda _m, _p: self._bump("stills"))

    def _bump(self, key: str):
        with self._rev_cv:
            self._revs[key] = self._revs.get(key, 0) + 1
            self._rev_cv.notify_all()

    def revisions(self) -> dict:
        with self._rev_cv:
            return dict(self._revs)

    # --------------------------------------------------------- preferences
    @property
    def prefs(self):
        return getattr(self._window, "preferences", None)

    def port(self) -> int:
        prefs = self.prefs
        return int(getattr(prefs, "remote_port", DEFAULT_PORT) or DEFAULT_PORT)

    def name(self) -> str:
        prefs = self.prefs
        name = getattr(prefs, "remote_name", "") if prefs is not None else ""
        return name or socket.gethostname() or theme.APP_NAME

    def devices(self) -> list:
        prefs = self.prefs
        return list(getattr(prefs, "remote_devices", ()) or ()) \
            if prefs is not None else []

    # --------------------------------------------------------------- state
    def is_raised(self) -> bool:
        return self._httpd is not None

    def pairing_code(self) -> str:
        return self._code if self.is_raised() else ""

    def error(self) -> str:
        return self._error

    def addresses(self) -> list[str]:
        """The addresses read when the server was raised.  Cached, because
        the Remote screen prints them from ``paint_extra`` and
        ``local_addresses`` asks the resolver for this machine's name — a
        call that can stall for seconds on a PC with an odd DNS, which on
        a paint path is a frozen window (audit 2026-09-06)."""
        return list(self._addresses)

    def new_code(self):
        # Six digits, from the OS's randomness.  Zero-padded so it always
        # prints as six.
        self._code = "%06d" % secrets.randbelow(1_000_000)

    # --------------------------------------------------------------- raise
    def raise_(self) -> bool:
        """Bind and listen.  ``False`` with ``error()`` set when the port is
        taken or the firewall refuses; the screen prints the sentence."""
        if self._httpd is not None:
            return True
        # A window that was closed and raised again — the smoke test does
        # this; the real app's close ends the process — is open for business.
        self._closing = False
        self._error = ""
        port = self.port()
        try:
            httpd = ThreadingHTTPServer(("0.0.0.0", port), _Handler)
        except OSError as exc:
            self._error = "could not listen on port %d: %s" % (port, exc)
            self.state_changed.emit()
            return False
        httpd.daemon_threads = True
        httpd.remote = self
        self._httpd = httpd
        self._addresses = local_addresses()
        self._generation += 1
        self._failures = 0
        self.new_code()
        gen = self._generation
        t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.25},
                             name="cinema-remote-http", daemon=True)
        t.start()
        b = threading.Thread(target=self._beacon_loop, args=(gen,),
                             name="cinema-remote-beacon", daemon=True)
        b.start()
        self._threads = [t, b]
        self.state_changed.emit()
        return True

    def lower(self):
        """Stop listening.  Handler threads are not joined — one of them may
        be waiting on this very thread through the marshal, and a join here
        would be the deadlock §10.4's rule is otherwise careful about."""
        httpd, self._httpd = self._httpd, None
        self._generation += 1
        self._code = ""
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:                        # pragma: no cover
                pass
        self.state_changed.emit()

    def shutting_down(self):
        """``closeEvent``: no more GUI calls will be answered."""
        self._closing = True
        self.lower()

    # --------------------------------------------------------------- beacon
    def _beacon_loop(self, generation: int):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.settimeout(0.25)
            sock.bind(("0.0.0.0", BEACON_PORT))
        except OSError as exc:
            # A second Cinéma on the same PC, or a firewall.  HTTP still
            # works by typed address; discovery is the nicety.
            self._beacon_error = "discovery is off: port %d is taken (%s)" % (
                BEACON_PORT, exc)
            return
        self._beacon_error = ""
        try:
            while self._generation == generation and self._httpd is not None:
                try:
                    data, addr = sock.recvfrom(256)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if data.strip() != PROBE:
                    continue
                reply = REPLY_HEAD + json.dumps({
                    "name": self.name(), "port": self.port(),
                    "wire": WIRE_VERSION, "app": theme.APP_NAME,
                }).encode("utf-8")
                try:
                    sock.sendto(reply, addr)
                except OSError:
                    pass
        finally:
            sock.close()

    # -------------------------------------------------------------- marshal
    @Slot(object)
    def _on_gui(self, call):
        try:
            call.result = call.fn()
        except BaseException as exc:             # noqa: BLE001 — carried back
            call.error = exc

    def on_gui(self, fn):
        """Run ``fn`` on the GUI thread and return its answer.  Raises what
        it raised.  Called from request threads only."""
        if self._closing:
            raise RemoteError(503, "Cinéma is closing")
        call = _Call(fn)
        self._invoke.emit(call)
        if call.error is not None:
            raise call.error
        return call.result

    # -------------------------------------------------------------- pairing
    def try_pair(self, code: str, device_name: str) -> str | None:
        """Trade a code for a token, on the GUI thread (it writes prefs)."""
        def work():
            if not self.is_raised():
                raise RemoteError(503, "the remote is lowered")
            if not hmac.compare_digest(str(code or ""), self._code):
                self._failures += 1
                if self._failures >= MAX_PAIR_FAILURES:
                    self._error = ("lowered after %d wrong pairing codes"
                                   % MAX_PAIR_FAILURES)
                    self.lower()
                else:
                    self.state_changed.emit()
                return None
            token = secrets.token_urlsafe(32)
            prefs = self.prefs
            name = (str(device_name or "").strip() or "Remote")[:40]
            if prefs is None or not prefs.add_remote_device(
                    name, token_hash(token), _now_iso()):
                raise RemoteError(500, "could not record the device")
            self._failures = 0
            self.new_code()
            self.state_changed.emit()
            return token
        return self.on_gui(work)

    def token_ok(self, token: str) -> bool:
        if not token:
            return False
        digest = token_hash(token)
        for dev in self.devices():
            if hmac.compare_digest(str(dev.get("token_hash", "")), digest):
                return True
        return False

    def revoke(self, index: int) -> bool:
        prefs = self.prefs
        if prefs is None:
            return False
        ok = prefs.remove_remote_device(index)
        if ok:
            self.state_changed.emit()
        return ok

    # ------------------------------------------------------- the strip cutter
    def strip_status(self, source, start: bool) -> dict:
        """Which of the five frames exist for this source, and whether a run
        is going.  ``start`` begins one when slots are missing.  GUI thread."""
        if source is None:
            return {"slots": {}, "running": False, "marks": []}
        key = (source.file_id, source.probe_signature)
        book = stills.read_strip_book(source.strip_json_at())
        marks = list(book.get("strip_marks_live") or ())
        slots = {}
        for slot in range(1, theme.HL_SEG_COUNT + 1):
            path = source.strip_at(slot)
            if path.is_file():
                slots[slot] = "/still/%d/%d.jpg" % (source.file_id, slot)
        running = (self._strip_cutter is not None
                   and self._strip_cutter.is_running()
                   and self._strip_key == key)
        if start and len(slots) < theme.HL_SEG_COUNT and not running:
            self._start_strip(source, key)
            running = True
        return {"slots": slots, "running": running, "marks": marks}

    def _start_strip(self, source, key):
        if self._strip_cutter is None:
            library = getattr(self._window, "library", None)
            data_dir = library.data_dir() if library is not None else None
            self._strip_cutter = stills.StripCutter(self, data_dir=data_dir)
            self._strip_cutter.finished.connect(lambda _p: self._bump("stills"))
            self._strip_cutter.slot_ready.connect(
                lambda _i, _p: self._bump("stills"))
        self._strip_cutter.cancel()
        self._strip_key = key
        try:
            self._strip_cutter.start(source, theme.HL_STRIP_MARKS,
                                     search=theme.HL_STRIP_SEARCH,
                                     cut_w=theme.HL_STILL_CUT_W,
                                     quality=theme.HL_STRIP_QUALITY)
        except Exception:
            pass

    def bin_strip_slot(self, source, slot: int) -> bool:
        if source is None or self._strip_cutter is None:
            if source is None:
                return False
            self._start_strip(source, (source.file_id, source.probe_signature))
        try:
            self._strip_key = (source.file_id, source.probe_signature)
            self._strip_cutter.bin_slot(source, int(slot), theme.HL_STRIP_MARKS,
                                        search=theme.HL_STRIP_SEARCH,
                                        cut_w=theme.HL_STILL_CUT_W,
                                        quality=theme.HL_STRIP_QUALITY)
            return True
        except Exception:
            return False


# ============================================================ the API

class _Api:
    """One request's view of the app.  Built per request by the handler;
    every method that touches a store wraps itself in ``on_gui``."""

    def __init__(self, remote: RemoteServer):
        self.remote = remote
        self.w = remote._window

    # --------------------------------------------------------- shorthand
    @property
    def profile(self):
        return self.w.profile

    @property
    def library(self):
        return self.w.library

    @property
    def logs(self):
        return self.w.logs

    def _log_of(self, media_id: str):
        """The film log or the TV log, whichever this title is in or belongs
        in (``MainWindow._log_for``'s answer)."""
        return self.w._log_for(self.account_id(), media_id,
                               self.library.hydrate(MediaRef(media_id=media_id))
                               if self.library is not None and media_id
                               else None)[0]

    @property
    def tags(self):
        return self.w.tags

    def account_id(self) -> str:
        return self.profile.live_account_id() if self.profile else ""

    def data_dir(self):
        return self.library.data_dir() if self.library is not None else None

    # ---------------------------------------------------------- pictures
    def pictures(self, media_ids) -> dict:
        """§24's tile pictures as URLs — ``MainWindow.picture_views`` with
        the path turned into an address.  GUI thread."""
        out = {}
        store = getattr(self.w, "title_stills", None)
        if store is None or not store.is_open():
            return out
        ids = [m for m in media_ids if m]
        for media_id, row in store.records_for(ids).items():
            path = stills.tile_path(int(row["still_file_id"]),
                                    float(row["still_at_ms"]) / 1000.0,
                                    self.data_dir())
            if not path.exists():
                continue
            out[media_id] = {
                "url": "/still/%d/%s" % (int(row["still_file_id"]), path.name),
                "focus_x": float(row["still_focus_x"]),
                "focus_y": float(row["still_focus_y"]),
                "zoom": float(row["still_zoom"]),
            }
        return out

    def queue_pictures(self, media_ids, views):
        """Ask the sweeper for what is missing — ahead of what the desktop
        page had waiting, not instead of it (``show_person``'s rule)."""
        queue = getattr(self.w, "picture_queue", None)
        if queue is None:
            return
        missing = [m for m in media_ids if m and m not in views]
        if missing:
            queue.submit(missing + list(queue.pending()))

    def still_url_for_ref(self, ref) -> dict | None:
        """A Top 4 slot's chosen still — ``stills.view_for_ref`` as a URL."""
        if ref is None or getattr(ref, "still_at_s", None) is None:
            return None
        try:
            source = self.library.still_source(ref.media_id)
        except Exception:
            return None
        if source is None:
            return None
        path = source.still_at(ref.still_at_s)
        if not path.is_file():
            return None
        fx, fy, zoom = ref.still_frame()
        return {"url": "/still/%d/%s" % (source.file_id, path.name),
                "focus_x": fx, "focus_y": fy, "zoom": zoom}

    # -------------------------------------------------------------- hello
    def hello(self, paired: bool) -> dict:
        def work():
            lib = self.library
            return {
                "app": theme.APP_NAME,
                "version": theme.APP_VERSION,
                "wire": WIRE_VERSION,
                "name": self.remote.name(),
                "paired": bool(paired),
                "library": {
                    "available": bool(lib and lib.is_available()),
                    "title_count": int(lib.title_count()) if lib else 0,
                    "built_at": lib.built_at() if lib else "",
                },
                "account": self._account_json(),
            }
        return self.remote.on_gui(work)

    def _account_json(self) -> dict:
        p = self.profile
        if p is None:
            return {"id": "", "name": ""}
        return {"id": p.live_account_id(), "name": p.display_name()}

    def state(self) -> dict:
        def work():
            p = self.profile
            prefs = self.w.preferences
            accounts = [{"id": a.account_id, "name": a.display_name()}
                        for a in (p.accounts() if p else ())]
            return {
                "account": self._account_json(),
                "accounts": accounts,
                "revisions": self.remote.revisions(),
                "subtitle_scale": (prefs.playback_value("subtitle_scale")
                                   if prefs is not None else "100"),
                "library": {
                    "available": bool(self.library and
                                      self.library.is_available()),
                    "title_count": (int(self.library.title_count())
                                    if self.library else 0),
                },
            }
        return self.remote.on_gui(work)

    # --------------------------------------------------------------- home
    def home(self) -> dict:
        def work():
            page = self.w.home_page
            p = self.profile
            top4 = []
            for ref in (p.top_4() if p else (None,) * 4):
                if ref is None:
                    top4.append(None)
                    continue
                item = self.library.hydrate(ref) if self.library else None
                top4.append({
                    "ref": ref_json(ref),
                    "item": item_json(item),
                    "still": self.still_url_for_ref(ref),
                })
            # The resume block — ``HomePage.refresh_resume``'s derivation.
            resume = None
            ref = page._resume_ref()
            if ref is not None:
                item = self.library.hydrate(ref) if self.library else None
                position = p.resume_position(ref.media_id)
                entry = page._resume_entry(ref.media_id)
                if entry is not None and (entry.duration_s or 0) > 0:
                    duration_s = float(entry.duration_s)
                else:
                    duration_s = (getattr(item, "runtime_min", 0) or 0) * 60
                fraction = (min(1.0, position / duration_s)
                            if duration_s > 0 else 0.0)
                remaining = ("%d min left"
                             % max(1, round((duration_s - position) / 60))
                             if duration_s > 0 else "")
                still = None
                file_id = p.resume_file_id(ref.media_id)
                source = self.library.still_source(ref.media_id, file_id) \
                    if self.library else None
                if source is not None:
                    from .home_page import HERO_STILL_QUANT_S
                    at_s = HERO_STILL_QUANT_S * round(
                        position / HERO_STILL_QUANT_S)
                    if source.duration_s:
                        at_s = max(0.0, min(at_s,
                                            float(source.duration_s) - 1.0))
                    path = source.still_at(at_s)
                    if path.is_file():
                        still = {"url": "/still/%d/%s"
                                 % (source.file_id, path.name)}
                resume = {
                    "media_id": ref.media_id,
                    "title": (getattr(item, "title_text", "")
                              or ref.media_title or ref.media_id),
                    "episode_line": (entry.episode_text() if entry else "")
                    or getattr(item, "meta_text", "") or "",
                    "fraction": fraction,
                    "remaining": remaining,
                    "wash_index": (getattr(item, "wash_index", None)
                                   if item is not None else ref.wash_index),
                    "position_s": position,
                    "still": still,
                }
            from .home_page import RECENTLY_WATCHED_RAIL, WATCHLIST_RAIL
            recent = page._hydrate(RECENTLY_WATCHED_RAIL,
                                   p.recently_watched() if p else ())
            watch = page._hydrate(WATCHLIST_RAIL, p.watchlist() if p else ())
            ids = [i.media_id for i in recent.items] + \
                  [i.media_id for i in watch.items]
            views = self.pictures(ids)
            self.queue_pictures(ids, views)
            return {
                "top4": top4,
                "resume": resume,
                "recently_watched": rail_json(recent, page._progress_for(recent)),
                "watchlist": rail_json(watch),
                "watchlist_ids": sorted(page.watchlist_ids()),
                "pictures": views,
                "account": self._account_json(),
            }
        return self.remote.on_gui(work)

    # ------------------------------------------------------------ explore
    @staticmethod
    def _flag(q: dict, key: str, default: bool) -> bool:
        v = (q.get(key) or [""])[0]
        if v == "":
            return default
        return v not in ("0", "false", "no", "off")

    def _explore_query(self, q: dict) -> tuple:
        """``ExplorePage._current_query`` from query-string parameters, with
        ``_prune_filters`` applied: a value the scope no longer offers is
        dropped, and the caller is told what was applied."""
        page = self.w.explore_page
        source = (q.get("source") or ["movies"])[0]
        sub = (q.get("sub") or [""])[0] or None
        if sub not in ("live_action", "animated", "anime"):
            sub = None
        filters = {k: (q.get(k) or [""])[0] for k in
                   ("genre", "year", "length", "country", "language")}
        hidden = {
            "adult": self._flag(q, "hide_adult", True),
            "non4k": self._flag(q, "hide_non4k", False),
            "logged": self._flag(q, "hide_logged", False),
        }
        media_kind = "tv" if source == "tv" else "movie"

        def build(f):
            return LibraryQuery(
                media_kind=media_kind,
                tv_category=sub if media_kind == "tv" else None,
                genre=f["genre"] or None,
                decade=decade_value(f["year"] or ""),
                runtime_band=page._band_of(f["length"] or ""),
                country=f["country"] or None,
                language=f["language"] or None,
                hide_adult=hidden["adult"],
                hide_non4k=hidden["non4k"],
                hide_logged=hidden["logged"],
                logged_ids=tuple(sorted(page.logged_library_ids())),
                tag_adult_yes=(self.tags.claimed_ids(user_tags.ADULT)
                               if self.tags is not None else ()),
                tag_adult_no=(self.tags.denied_ids(user_tags.ADULT)
                              if self.tags is not None else ()),
            )
        # Prune, the page's way: every set dimension is checked against the
        # scope's option list and dropped when it is not there.
        query = build(filters)
        options = self._options(query)
        for key in ("genre", "year", "length", "country", "language"):
            if filters[key] and filters[key] not in options[key]:
                filters[key] = ""
        query = build(filters)
        return query, filters, hidden, media_kind, sub, options

    def _options(self, query) -> dict:
        lib = self.library
        scope = query.option_scope()
        if lib is None:
            return {k: [] for k in ("year", "genre", "country", "language",
                                    "length")}
        return {
            "year": [decade_label(d) for d in lib.decade_options(scope)],
            "genre": list(lib.genre_options(scope)),
            "country": list(lib.country_options(scope)),
            "language": list(lib.language_options(scope)),
            "length": [label for key, label, _lo, _hi in RUNTIME_BANDS
                       if lib.count(replace(scope, runtime_band=key))],
        }

    def explore(self, q: dict) -> dict:
        def work():
            from .library import RAIL_FLOOR
            page = self.w.explore_page
            query, filters, hidden, media_kind, sub, options = \
                self._explore_query(q)
            lib = self.library
            rails = []
            count = 0
            if lib is not None:
                specs = RailPool(lib, self.profile,
                                 rated_ids=page._rated_library_ids).edition(
                    query, filters["genre"] or None)
                rails = [lib.rail(spec, query) for spec in specs]
                rails = [r for r in rails
                         if len(r) >= RAIL_FLOOR or not r.spec.floored]
                count = lib.count(query)
            ids = []
            for r in rails:
                ids.extend(i.media_id for i in r.items)
            views = self.pictures(ids)
            self.queue_pictures(ids, views)
            return {
                "source": "tv" if media_kind == "tv" else "movies",
                "sub": sub,
                "filters": filters,
                "hidden": hidden,
                "count": int(count),
                "kind_word": "Series" if media_kind == "tv" else "Movies",
                "rails": [rail_json(r) for r in rails],
                "options": options,
                "pictures": views,
                "watchlist_ids": sorted(self.w.home_page.watchlist_ids()),
            }
        return self.remote.on_gui(work)

    def rail(self, q: dict) -> dict:
        """A capped rail in full — ``ExplorePage._open_full_rail``."""
        def work():
            page = self.w.explore_page
            key = (q.get("key") or [""])[0]
            query, filters, _h, _mk, _sub, _opts = self._explore_query(q)
            lib = self.library
            if lib is None or not key:
                raise RemoteError(404, "no such rail")
            specs = RailPool(lib, self.profile,
                             rated_ids=page._rated_library_ids).edition(
                query, filters["genre"] or None)
            spec = next((s for s in specs if s.rail_key == key), None)
            if spec is None:
                raise RemoteError(404, "no such rail")
            rail = lib.rail(spec, query, limit=-1)
            ids = [i.media_id for i in rail.items]
            views = self.pictures(ids)
            self.queue_pictures(ids, views)
            return {"rail": rail_json(rail), "pictures": views,
                    "watchlist_ids": sorted(self.w.home_page.watchlist_ids())}
        return self.remote.on_gui(work)

    # --------------------------------------------------------------- title
    def title(self, media_id: str, q: dict) -> dict:
        def work():
            page = self.w.home_page
            lib = self.library
            item = lib.item(media_id) if lib is not None else None
            if item is None:
                raise RemoteError(404, "not in the library")
            detail = page.title_detail(media_id)
            copies = []
            # §9.7d: the version this account chose leads, because a client
            # opens on the first; and the episodes name that version's files.
            leading = detail.copy_to_open(detail.resume_file_id) \
                if detail is not None and detail.versions else None
            for c in sorted(detail.copies if detail else (),
                            key=lambda c: leading is not None
                            and c is not leading):
                copies.append({
                    "label": c.label(), "resolution_class": c.resolution_class,
                    "hdr_format": c.hdr_format, "file_count": int(c.file_count),
                    "file_ids": [int(f) for f in c.file_ids],
                })
            episodes = [{"season": s, "episode": e, "title": t or "",
                         "file_id": int(detail.file_in(f, leading.file_ids)
                                        if leading is not None else f)}
                        for s, e, t, f in (detail.episodes if detail else ())]
            credits = [{"name": n, "label": l, "nconst": k}
                       for n, l, k in (detail.credits if detail else [])]
            tags_view = page.title_tags(media_id)
            file_ids = _ints((q.get("file_ids") or [""])[0])
            source = (lib.strip_source(media_id, tuple(file_ids))
                      if lib is not None else None)
            strip = self.remote.strip_status(
                source, start=self._flag(q, "strip", True))
            if source is not None:
                strip["file_id"] = int(source.file_id)
            meta = {}
            if detail is not None:
                meta["film"] = detail.meta_line(None)
                for s, e, t, _f in detail.episodes:
                    meta["%d:%d" % (s, e)] = detail.meta_line((s, e, t))
            views = self.pictures([media_id])
            return {
                "item": item_json(item),
                "genres": list(detail.genres) if detail else [],
                "languages": list(detail.languages) if detail else [],
                "countries": list(detail.countries) if detail else [],
                "imdb_rating": detail.imdb_rating if detail else None,
                "copies": copies,
                "episodes": episodes,
                "credits": credits,
                "meta_lines": meta,
                "in_watchlist": bool(detail.in_watchlist) if detail else False,
                "resume_s": float(detail.resume_s) if detail else 0.0,
                # 2026-09-07: which file the position is into — the band's
                # picker opens on this episode, and "Resume" is said only
                # about it (TitleDetail.resume_file_id).
                "resume_file_id": (int(detail.file_in(
                                       detail.resume_file_id,
                                       leading.file_ids if leading is not None
                                       else ()))
                                   if detail is not None
                                   and detail.resume_file_id is not None
                                   else None),
                "logged": bool(page.title_logged(media_id)),
                "tags": {"claims": dict(getattr(tags_view, "claims", {}) or {}),
                         "rows": [list(r) for r in
                                  (getattr(tags_view, "rows", ()) or ())]},
                "strip": strip,
                "pictures": views,
            }
        return self.remote.on_gui(work)

    def strip(self, media_id: str, q: dict) -> dict:
        def work():
            lib = self.library
            file_ids = _ints((q.get("file_ids") or [""])[0])
            source = (lib.strip_source(media_id, tuple(file_ids))
                      if lib is not None else None)
            out = self.remote.strip_status(source, start=self._flag(q, "start", True))
            if source is not None:
                out["file_id"] = int(source.file_id)
            return out
        return self.remote.on_gui(work)

    def bin_still(self, media_id: str, body: dict) -> dict:
        def work():
            lib = self.library
            file_ids = [int(f) for f in (body.get("file_ids") or ())]
            slot = int(body.get("slot") or 0)
            source = (lib.strip_source(media_id, tuple(file_ids))
                      if lib is not None else None)
            if source is None or not (1 <= slot <= theme.HL_SEG_COUNT):
                raise RemoteError(400, "no such frame")
            book = stills.read_strip_book(source.strip_json_at())
            marks = list(book.get("strip_marks_live") or ())
            old = (float(marks[slot - 1]) * float(source.duration_s or 0)
                   if slot - 1 < len(marks) else None)
            ok = self.remote.bin_strip_slot(source, slot)
            if ok and old is not None and hasattr(self.w, "discard_tile_picture"):
                self.w.discard_tile_picture(media_id, source.file_id, old)
            return {"ok": bool(ok)}
        return self.remote.on_gui(work)

    def use_as_picture(self, media_id: str, body: dict) -> dict:
        """The band's *Use as tile picture* — the current strip frame."""
        def work():
            lib = self.library
            file_ids = [int(f) for f in (body.get("file_ids") or ())]
            slot = int(body.get("slot") or 0)
            source = (lib.strip_source(media_id, tuple(file_ids))
                      if lib is not None else None)
            if source is None or not (1 <= slot <= theme.HL_SEG_COUNT):
                raise RemoteError(400, "no such frame")
            book = stills.read_strip_book(source.strip_json_at())
            marks = list(book.get("strip_marks_live") or ())
            if slot - 1 >= len(marks):
                raise RemoteError(400, "no such frame")
            at_s = float(marks[slot - 1]) * float(source.duration_s or 0)
            path = source.strip_at(slot)
            self.w.set_tile_picture(media_id, source.file_id, at_s, str(path))
            return {"ok": True}
        return self.remote.on_gui(work)

    def person(self, nconst: str) -> dict:
        def work():
            lib = self.library
            if lib is None:
                raise RemoteError(404, "no library")
            name, roles, items = lib.person(
                nconst, self.w.explore_page.hide_scope())
            if not name and not items:
                raise RemoteError(404, "unknown person")
            ids = [i.media_id for i in items]
            views = self.pictures(ids)
            self.queue_pictures(ids, views)
            return {"name": name, "roles": list(roles),
                    "items": [item_json(i) for i in items],
                    "pictures": views,
                    "watchlist_ids": sorted(self.w.home_page.watchlist_ids())}
        return self.remote.on_gui(work)

    def suggest(self, q: dict) -> dict:
        def work():
            lib = self.library
            text = (q.get("q") or [""])[0]
            purpose = (q.get("for") or ["explore"])[0]
            if lib is None:
                return {"items": [], "logged": []}
            if purpose == "explore":
                query, *_rest = self._explore_query(q)
                items = lib.suggest_titles(text, query,
                                           limit=theme.SUGGEST_LIMIT)
            elif purpose == "watchlist":
                items = self.w.home_page.suggest_for_watchlist(
                    text, limit=theme.SUGGEST_LIMIT)
            else:
                items = lib.suggest_titles(text, limit=theme.SUGGEST_LIMIT)
            logged = self.w.logged_ids()
            return {"items": [item_json(i) for i in items],
                    "logged": [i.media_id for i in items
                               if i.media_id in logged]}
        return self.remote.on_gui(work)

    # ------------------------------------------------------------ playback
    def playback(self, media_id: str, body: dict) -> dict:
        """``MainWindow.play_title`` up to the point the player opens: which
        copy, which entry, from where, with which tracks — and the
        Recently Watched trace, written before playback for §8's reason."""
        def work():
            lib, p = self.library, self.profile
            if lib is None or p is None:
                raise RemoteError(503, "no library")
            detail = lib.detail(media_id)
            if detail is None:
                raise RemoteError(404, "not in the library")
            if body.get("start_over"):
                p.clear_resume(media_id)
            file_ids = [int(f) for f in (body.get("file_ids") or ())]
            if not file_ids:
                copy = replace(detail, chosen_version=p.version_choice(
                    media_id)).copy_to_open(p.resume_file_id(media_id))
                file_ids = list(copy.file_ids) if copy is not None else []
            else:
                for copy in detail.copies:
                    if copy.version_key and \
                            set(copy.file_ids) == set(file_ids):
                        p.set_version_choice(media_id, copy.version_key)
            entries = lib.play_entries(media_id, tuple(file_ids))
            entry_index, position_s = 0, 0.0
            paused = detail.file_in(p.resume_file_id(media_id), file_ids)
            # 2026-09-07 — ``MainWindow.play_title``'s PlayForm rule: the
            # band's picker names the episode (``file_id``); that entry
            # opens, resuming only when it is the one the resume is into.
            wanted = body.get("file_id")
            try:
                wanted = int(wanted) if wanted is not None else None
            except (TypeError, ValueError):
                wanted = None
            wanted = detail.file_in(wanted, file_ids)
            if wanted is not None and not any(e.file_id == wanted
                                              for e in entries):
                wanted = None
            if wanted is not None:
                for i, e in enumerate(entries):
                    if e.file_id == wanted:
                        entry_index = i
                        if paused == wanted:
                            position_s = p.resume_position(media_id)
                        break
            else:
                for i, e in enumerate(entries):
                    if paused is not None and e.file_id == paused:
                        entry_index = i
                        position_s = p.resume_position(media_id)
                        break
            if position_s <= 0 and wanted is None and \
                    detail.item.media_kind != "tv":
                position_s = p.resume_position(media_id)
            if entries and paused != p.resume_file_id(media_id) \
                    and entries[entry_index].duration_s:
                position_s = min(position_s, max(
                    0.0, entries[entry_index].duration_s - 30.0))
            if entries:
                self.w.profile.record_watched(MediaRef(
                    media_id=media_id, media_title=detail.item.title_text,
                    wash_index=detail.item.wash_index))
            tracks = {}
            for which in ("audio", "subtitle"):
                choice = p.track_choice(media_id, which)
                if choice:
                    tracks[which] = choice
            entry_dicts = []
            for e in entries:
                d = entry_json(e)
                # crop.json's answer, in source pixels, so the remote's end
                # roll seeds its picture box exactly as the desktop's does
                # (main_window.picture_rect_for_file); None both for "no
                # entry" and "the whole frame is picture".
                rect = self.w.picture_rect_for_file(e.file_id,
                                                    e.probe_signature)
                d["picture_rect"] = list(rect) if rect else None
                entry_dicts.append(d)
            return {
                "media_id": media_id,
                "title_text": detail.item.title_text,
                "media_kind": detail.item.media_kind,
                "meta_text": detail.item.meta_text,
                "entries": entry_dicts,
                "entry_index": entry_index,
                "position_s": float(position_s),
                "track_choices": tracks,
                "logged": bool(self.w.is_title_logged(media_id)),
            }
        return self.remote.on_gui(work)

    def position(self, body: dict) -> dict:
        def work():
            p = self.profile
            media_id = str(body.get("media_id") or "")
            if p is None or not media_id:
                raise RemoteError(400, "media_id")
            ok = p.set_resume(media_id, float(body.get("position_s") or 0.0),
                              body.get("file_id"))
            return {"ok": bool(ok)}
        return self.remote.on_gui(work)

    def entry_finished(self, body: dict) -> dict:
        """§18.15 — ``MainWindow.on_entry_finished`` with the next entry
        named by the client, which is the one holding the entry list."""
        def work():
            p = self.profile
            media_id = str(body.get("media_id") or "")
            if p is None or not media_id:
                raise RemoteError(400, "media_id")
            following = body.get("next_file_id")
            if body.get("media_kind") == "tv" and following is not None:
                p.set_resume(media_id, 0.0, int(following))
            else:
                p.clear_resume(media_id)
            return {"ok": True}
        return self.remote.on_gui(work)

    def track_chosen(self, body: dict) -> dict:
        def work():
            p = self.profile
            media_id = str(body.get("media_id") or "")
            which = str(body.get("which") or "")
            if p is None or not media_id:
                raise RemoteError(400, "media_id")
            ok = p.set_track_choice(media_id, which, int(body.get("track_id", 0)),
                                    str(body.get("track_name") or ""))
            return {"ok": bool(ok)}
        return self.remote.on_gui(work)

    # ------------------------------------------------------------- writes
    def watchlist(self, body: dict) -> dict:
        def work():
            media_id = str(body.get("media_id") or "")
            action = str(body.get("action") or "toggle")
            if not media_id:
                raise RemoteError(400, "media_id")
            if action == "add":
                self.w.add_to_watchlist(media_id)
            elif action == "remove":
                self.w.remove_from_watchlist(media_id)
            else:
                self.w.toggle_watchlist(media_id)
            return {"ok": True,
                    "in_watchlist": bool(self.profile.in_watchlist(media_id))}
        return self.remote.on_gui(work)

    def tag(self, body: dict) -> dict:
        def work():
            media_id = str(body.get("media_id") or "")
            if "label" in body:
                self.w.create_title_tag(media_id, str(body.get("label") or ""))
            else:
                self.w.set_title_tag(media_id, str(body.get("tag") or ""),
                                     bool(body.get("value")))
            return {"ok": True}
        return self.remote.on_gui(work)

    def modify_rows(self, media_id: str, q: dict) -> dict:
        def work():
            from .modify_popup import rows_for
            tags = self.tags
            if tags is None:
                return {"rows": [], "claims": 0}
            query = (q.get("q") or [""])[0]
            rows = rows_for(tags, media_id, query)
            claims = sum(1 for v in tags.claims(media_id).values() if v == 1)
            return {"rows": [list(r) for r in rows], "claims": int(claims)}
        return self.remote.on_gui(work)

    def account(self, body: dict) -> dict:
        def work():
            p = self.profile
            if p is None:
                raise RemoteError(503, "no profile")
            action = str(body.get("action") or "")
            if action == "swap":
                p.swap_to(str(body.get("id") or ""))
            elif action == "new":
                p.new_account(str(body.get("name") or ""))
            elif action == "rename":
                p.rename_account(str(body.get("id") or p.live_account_id()),
                                 str(body.get("name") or ""))
            else:
                raise RemoteError(400, "action")
            return {"ok": True, "account": self._account_json()}
        return self.remote.on_gui(work)

    def top4(self, body: dict) -> dict:
        def work():
            p, lib = self.profile, self.library
            if p is None:
                raise RemoteError(503, "no profile")
            action = str(body.get("action") or "")
            rank = int(body.get("rank") or 0)
            if action == "set":
                media_id = str(body.get("media_id") or "")
                item = lib.item(media_id) if lib is not None else None
                if item is None:
                    raise RemoteError(404, "not in the library")
                held = p.top_4_rank(media_id)
                refs = list(p.top_4())
                if held == rank:
                    p.set_top_4_slot(rank, None)
                elif held:
                    p.set_top_4_slot(rank, refs[held - 1])
                else:
                    p.set_top_4_slot(rank, MediaRef(
                        media_id=media_id, media_title=item.title_text,
                        wash_index=item.wash_index))
            elif action == "remove":
                p.set_top_4_slot(rank, None)
            elif action == "move":
                step = int(body.get("step") or 0)
                other = rank + step
                refs = list(p.top_4())
                if 1 <= rank <= 4 and 1 <= other <= 4:
                    refs[rank - 1], refs[other - 1] = refs[other - 1], refs[rank - 1]
                    p.set_top_4(refs)
            else:
                raise RemoteError(400, "action")
            return {"ok": True}
        return self.remote.on_gui(work)

    def subtitle(self, body: dict) -> dict:
        """Playback › Subtitle size, the one Playback row with an analogue
        on a <video> element (§18 spec 6.3).  It is the household's choice
        in preferences.json, written as the desktop's screen writes it and
        followed by the same libVLC rebuild rule, so the base's next film
        and the remote's next cue agree."""
        def work():
            prefs = self.w.preferences
            if prefs is None:
                raise RemoteError(503, "no preferences")
            value = str(body.get("value") or "")
            ok = prefs.set_playback("subtitle_scale", value)
            if ok and hasattr(self.w, "on_playback_changed"):
                self.w.on_playback_changed()
            if not ok and prefs.playback_value("subtitle_scale") != value:
                raise RemoteError(400, "not a subtitle size this build offers")
            return {"ok": True,
                    "subtitle_scale": prefs.playback_value("subtitle_scale")}
        return self.remote.on_gui(work)

    # ---------------------------------------------------------------- log
    def log_page(self, q: dict) -> dict:
        """One whole ledger, joined — ``LogPage.rebuild`` as JSON.  Filter,
        search and sort happen on the client, as they do on the page.

        ``?kind=tv`` is the TV log; anything else is the films.  Never both:
        they are numbered separately, so a mixed list would repeat numbers."""
        kind = "tv" if (q.get("kind") or [""])[0] == "tv" else "movie"

        def work():
            log = self.logs.for_kind(kind) if self.logs is not None else None
            lib = self.library
            account = self.account_id()
            rows = []
            if log is not None and account:
                entries = log.entries(account)
                refs = [MediaRef(media_id=e.media_id, media_title=e.media_title)
                        for e in entries if not e.is_manual]
                items = {}
                if lib is not None and refs:
                    for item in lib.hydrate_all(refs):
                        if item is not None:
                            items[item.media_id] = item
                for e in entries:
                    item = items.get(e.media_id)
                    rows.append({
                        "media_id": e.media_id, "log_index": e.log_index,
                        "title": e.media_title or (item.title_text if item else ""),
                        "year": (e.manual_year if e.is_manual
                                 else (item.year if item else None)),
                        "kind_text": ("MANUAL" if e.is_manual else
                                      ("TV" if kind == "tv" else "FILM")),
                        "star_halves": e.star_halves,
                        "enjoyment": e.enjoyment_score,
                        "watch_count": e.watch_count, "note": e.log_text,
                        "is_manual": bool(e.is_manual),
                        "wash_index": wash_index_for(e.media_id),
                    })
            return {
                "account": self._account_json(),
                "kind": kind,
                "rows": rows,
                "total": int(log.entry_count(account)) if log and account else 0,
                "rewatched": (int(log.rewatch_count(account))
                              if log and account else 0),
                "next_log_index": (int(log.next_log_index(account))
                                   if log and account else 1),
            }
        return self.remote.on_gui(work)

    def log_entry(self, q: dict) -> dict:
        def work():
            lib = self.library
            account = self.account_id()
            media_id = (q.get("media_id") or [""])[0]
            log = self._log_of(media_id)
            entry = log.entry(account, media_id) if log and account else None
            item = (lib.hydrate(MediaRef(media_id=media_id))
                    if lib is not None and media_id else None)
            return {
                "entry": log_entry_json(entry),
                "next_log_index": (int(log.next_log_index(account))
                                   if log and account else 1),
                "item": item_json(item),
                "pictures": self.pictures([media_id]) if media_id else {},
            }
        return self.remote.on_gui(work)

    def log_write(self, body: dict) -> dict:
        def work():
            account = self.account_id()
            if self.logs is None or not account:
                raise RemoteError(503, "no log")
            action = str(body.get("action") or "")
            media_id = str(body.get("media_id") or "")
            # A typed title is in no library, so only the client can say it is
            # a show: ``"kind": "tv"``.
            log = (self.logs.for_kind(str(body.get("kind") or ""))
                   if action == "manual" else self._log_of(media_id))
            result = None
            if action == "add":
                result = log.add_entry(
                    account, media_id,
                    media_title=str(body.get("media_title") or ""),
                    star_halves=body.get("star_halves"),
                    enjoyment_score=body.get("enjoyment_score"),
                    log_text=str(body.get("log_text") or ""),
                    watch_count=int(body.get("watch_count") or 1))
                if result is None:
                    existing = log.entry(account, media_id)
                    return {"ok": False, "entry": log_entry_json(existing),
                            "reason": ("already logged" if existing
                                       else (log.error() or "not saved"))}
            elif action == "manual":
                result = log.add_manual_entry(
                    account, str(body.get("media_title") or ""),
                    manual_year=body.get("manual_year"),
                    star_halves=body.get("star_halves"),
                    enjoyment_score=body.get("enjoyment_score"),
                    log_text=str(body.get("log_text") or ""),
                    watch_count=int(body.get("watch_count") or 1))
                if result is None:
                    return {"ok": False, "reason": log.error() or "not saved"}
            elif action == "set":
                field = str(body.get("field") or "")
                value = body.get("value")
                setters = {
                    "star_halves": log.set_star_halves,
                    "enjoyment_score": log.set_enjoyment_score,
                    "log_text": log.set_log_text,
                    "watch_count": log.set_watch_count,
                    "media_title": log.set_media_title,
                    "manual_year": log.set_manual_year,
                }
                if field not in setters:
                    raise RemoteError(400, "field")
                ok = setters[field](account, media_id, value)
                result = log.entry(account, media_id)
                return {"ok": bool(ok), "entry": log_entry_json(result),
                        "reason": "" if ok else (log.error() or "not saved")}
            elif action == "attach":
                target = str(body.get("target_media_id") or "")
                ok = (not self.logs.is_logged(account, target)
                      and log.attach(account, media_id, target,
                                     str(body.get("media_title") or "")))
                return {"ok": bool(ok)}
            elif action == "delete":
                ok = log.delete_entry(account, media_id)
                return {"ok": bool(ok)}
            else:
                raise RemoteError(400, "action")
            return {"ok": True, "entry": log_entry_json(result)}
        return self.remote.on_gui(work)

    # ------------------------------------------------------------- picker
    def choose(self, q: dict) -> dict:
        """``I CAN'T CHOOSE`` — the comb's histogram, the four switch costs
        and, on ``pull=1``, the winner.  The client draws and animates; this
        side counts and chooses, so a dropped frame cannot change the film
        (§21's one mechanical decision)."""
        def work():
            from .choose_popup import _Band
            lib = self.library
            if lib is None:
                raise RemoteError(503, "no library")
            query, filters, hidden, media_kind, sub, _opts = \
                self._explore_query(q)
            base = LibraryQuery(
                media_kind=media_kind,
                tv_category=sub if media_kind == "tv" else None,
                tag_adult_yes=query.tag_adult_yes,
                tag_adult_no=query.tag_adult_no)
            switches = {
                "watchlist": self._flag(q, "watchlist", False),
                "adult": self._flag(q, "adult", True),
                "logged": self._flag(q, "logged", False),
                "only4k": self._flag(q, "only4k", False),
            }
            lo_raw = (q.get("lo") or [""])[0]
            hi_raw = (q.get("hi") or [""])[0]
            lo = int(lo_raw) if lo_raw else None
            hi = int(hi_raw) if hi_raw else None
            page = self.w.explore_page
            listed = sorted(self.w.home_page.watchlist_ids())

            def shelf(without="", armed="", bracket=True):
                s = dict(switches)
                if without:
                    s[without] = False
                if armed:
                    s[armed] = True
                band = _Band(lo, hi) if (bracket and (lo is not None
                                                     or hi is not None)) \
                    else None
                return replace(
                    base,
                    hide_adult=s["adult"],
                    hide_non4k=s["only4k"],
                    hide_logged=s["logged"],
                    logged_ids=(tuple(sorted(page.logged_library_ids()))
                                if s["logged"] else ()),
                    scope_only=s["watchlist"],
                    only_ids=tuple(listed) if s["watchlist"] else (),
                    runtime_band=band)
            current = shelf()
            count = lib.count(current)
            # ``ChoosePopup._recount``'s figures: an armed switch prints what
            # releasing it gives back, an unarmed one what arming it WOULD
            # cost — the number is there before the throw.  And §21.7's
            # rescue: at zero, whichever release (a switch, or the bracket)
            # leaves the larger shelf is named, so the client can point.
            costs = {}
            for k, on in switches.items():
                if on:
                    costs[k] = max(0, lib.count(shelf(without=k)) - count)
                else:
                    costs[k] = max(0, count - lib.count(shelf(armed=k)))
            rescue, best_gain = "", 0
            bracket_gain = 0
            if lo is not None or hi is not None:
                bracket_gain = max(0, lib.count(shelf(bracket=False)) - count)
            if count == 0:
                for k, on in switches.items():
                    if on and costs[k] > best_gain:
                        rescue, best_gain = k, costs[k]
                if bracket_gain > best_gain:
                    rescue, best_gain = "bracket", bracket_gain
            comb_lo = theme.COMB_TV_LO if media_kind == "tv" else theme.COMB_LO
            comb_bin = theme.COMB_TV_BIN if media_kind == "tv" else theme.COMB_BIN
            heights, without = lib.runtime_histogram(
                replace(current, runtime_band=None), comb_lo, comb_bin,
                theme.COMB_BINS)
            out = {"count": int(count), "costs": costs,
                   "rescue": rescue, "bracket_gain": int(bracket_gain),
                   "histogram": list(heights), "without_runtime": int(without),
                   "comb": {"lo": comb_lo, "bin": comb_bin,
                            "bins": theme.COMB_BINS}}
            if self._flag(q, "pull", False):
                exclude = tuple(sorted(
                    x for x in ((q.get("exclude") or [""])[0].split(",")) if x))
                item = lib.one_at_random(current, exclude)
                if item is None and exclude:
                    item = lib.one_at_random(current, ())
                out["item"] = item_json(item)
                if item is not None:
                    out["pictures"] = self.pictures([item.media_id])
            return out
        return self.remote.on_gui(work)

    # -------------------------------------------------------------- media
    def file_record(self, file_id: int) -> dict:
        """One file's probe facts and streams, straight off ``local_data.db``
        — the same per-call connection ``Library`` uses.  Request thread."""
        lib = self.library
        if lib is None:
            raise RemoteError(503, "no library")
        path = lib.local_db()
        if not path.is_file():
            raise RemoteError(503, "no local index")
        con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            row = con.execute(
                "SELECT f.file_id, f.rel_path, f.file_ext, f.size_bytes, "
                "f.mtime_ns, f.probe_signature, f.duration_s, f.container, "
                "f.video_codec, f.width, f.height, f.bit_depth, "
                "f.audio_count, f.subtitle_count, f.presence, f.probe_status, "
                "r.root_path FROM local_file f JOIN local_root r "
                "ON r.root_id = f.root_id WHERE f.file_id = ?",
                (int(file_id),)).fetchone()
            if row is None:
                raise RemoteError(404, "no such file")
            streams = con.execute(
                "SELECT stream_idx, stream_type, codec, lang, stream_title, "
                "channels, is_default, is_forced FROM local_stream "
                "WHERE file_id = ? ORDER BY stream_idx", (int(file_id),)
            ).fetchall()
        finally:
            con.close()
        rec = dict(row)
        rec["path"] = str(Path(rec["root_path"]) / rec["rel_path"])
        audio, subs = [], []
        for s in streams:
            kind = s["stream_type"]
            if kind == "audio":
                audio.append({
                    "index": len(audio), "stream_idx": s["stream_idx"],
                    "codec": s["codec"] or "", "lang": s["lang"] or "",
                    "title": s["stream_title"] or "",
                    "channels": s["channels"], "default": bool(s["is_default"]),
                })
            elif kind == "subtitle":
                codec = (s["codec"] or "").lower()
                subs.append({
                    "index": len(subs), "stream_idx": s["stream_idx"],
                    "codec": codec, "lang": s["lang"] or "",
                    "title": s["stream_title"] or "",
                    "default": bool(s["is_default"]),
                    "forced": bool(s["is_forced"]),
                    "text": codec in TEXT_SUBTITLES,
                })
        rec["audio"] = audio
        rec["subtitles"] = subs
        return rec

    @staticmethod
    def video_passes(rec: dict) -> bool:
        """The one question both ``playback_mode`` and ``stream_args`` ask:
        may this video stream go untouched?  8-bit H.264 within 1920 × 1080.
        ONE function, because the audit of 2026-09-06 found the two asking
        it differently — the mode checked the width and the command did
        not, so a 2048-wide H.264 was called ``transcode`` and then copied
        through at 2048 wide, over the remote's 1080p ceiling."""
        vcodec = (rec.get("video_codec") or "").lower()
        height = int(rec.get("height") or 0)
        width = int(rec.get("width") or 0)
        depth = rec.get("bit_depth")
        return (vcodec in DIRECT_VIDEO and 0 < height <= STREAM_MAX_H
                and width <= STREAM_MAX_W
                and (depth is None or int(depth) <= 8))

    @staticmethod
    def playback_mode(rec: dict) -> str:
        """``direct`` · ``remux`` · ``transcode`` — the file decides."""
        container = (rec.get("container") or "").lower()
        video_ok = _Api.video_passes(rec)
        audio = rec.get("audio") or []
        audio_ok = all((a.get("codec") or "").lower() in DIRECT_AUDIO
                       for a in audio)
        if not video_ok:
            return "transcode"
        if (any(c in container for c in DIRECT_CONTAINERS)
                and len(audio) <= 1 and audio_ok):
            return "direct"
        return "remux"

    def media_info(self, file_id: int) -> dict:
        rec = self.file_record(file_id)
        mode = self.playback_mode(rec)
        return {
            "file_id": int(rec["file_id"]),
            "duration_s": rec.get("duration_s"),
            "width": rec.get("width"), "height": rec.get("height"),
            "video_codec": rec.get("video_codec"),
            "container": rec.get("container"),
            "mode": mode,
            "present": rec.get("presence") == "present"
            and os.path.isfile(rec["path"]),
            "audio": rec["audio"],
            "subtitles": rec["subtitles"],
            "size_bytes": rec.get("size_bytes"),
        }

    def encoder(self) -> str:
        prefs = self.w.preferences
        return (getattr(prefs, "remote_encoder", "") or DEFAULT_ENCODER) \
            if prefs is not None else DEFAULT_ENCODER

    def ffmpeg(self) -> str:
        try:
            return stills.find_ffmpeg(self.data_dir())
        except Exception as exc:
            raise RemoteError(503, "ffmpeg is not installed: %s" % exc)

    def stream_args(self, rec: dict, t: float, audio_index: int,
                    max_h: int = 0) -> list:
        """The ffmpeg command for the ``remux``/``transcode`` paths.

        ``max_h`` (2026-09-07) is the remote's own panel height (``h=`` on
        the stream URL), honoured on the TRANSCODE path only and never above
        ``STREAM_MAX_H``: a 768-line screen asked for 768 lines gets 768 —
        the same picture it would have shown of a 1080-line stream, and a
        third fewer pixels for its decoder.  Copied video is untouched; the
        ceiling is "1080p at most", not "1080p always" (owner, 2026-09-06).
        """
        copy_video = self.video_passes(rec)
        audio = rec.get("audio") or []
        chosen = None
        for a in audio:
            if a["index"] == audio_index:
                chosen = a
        if chosen is None and audio:
            chosen = next((a for a in audio if a["default"]), audio[0])
        args = [self.ffmpeg(), "-hide_banner", "-loglevel", "error",
                "-nostdin", "-fflags", "+genpts"]
        if t > 0:
            args += ["-ss", "%.3f" % t]
        args += ["-i", rec["path"], "-map", "0:v:0"]
        if chosen is not None:
            args += ["-map", "0:a:%d" % chosen["index"]]
        args += ["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"]
        if copy_video:
            args += ["-c:v", "copy"]
        else:
            enc = self.encoder()
            args += ["-c:v", enc]
            if enc == "libx264":
                args += ["-preset", "veryfast", "-crf", "21",
                         "-profile:v", "high", "-level", "4.1",
                         "-x264-params", "keyint=48:min-keyint=48:scenecut=0"]
            else:
                args += ["-b:v", "8M", "-g", "48"]
            # Within 1920 × 1080 on both axes, aspect kept: a 2048-wide
            # scope frame comes down by its width, a 4K by its height.
            ceiling_h = STREAM_MAX_H
            if STREAM_MIN_H <= int(max_h or 0) < STREAM_MAX_H:
                ceiling_h = int(max_h)
            ceiling_w = int(round(ceiling_h * STREAM_MAX_W / STREAM_MAX_H))
            args += ["-vf", "scale='min(%d,iw)':'min(%d,ih)':"
                     "force_original_aspect_ratio=decrease:force_divisible_by=2"
                     % (ceiling_w, ceiling_h),
                     "-pix_fmt", "yuv420p"]
        if chosen is not None:
            if (chosen.get("codec") or "").lower() == "aac":
                args += ["-c:a", "copy"]
            else:
                args += ["-c:a", "aac", "-b:a", "192k", "-ac", "2"]
        args += ["-avoid_negative_ts", "make_zero",
                 "-movflags", "frag_keyframe+empty_moov+default_base_moof",
                 "-f", "mp4", "pipe:1"]
        return args

    def subtitle_vtt(self, rec: dict, sub_index: int) -> Path:
        """Extract one text subtitle track to WebVTT, cached beside the
        stills and invalidated by the probe signature."""
        subs = rec.get("subtitles") or []
        chosen = next((s for s in subs if s["index"] == sub_index), None)
        if chosen is None or not chosen["text"]:
            raise RemoteError(404, "no such subtitle track")
        data_dir = self.data_dir()
        if data_dir is None:
            raise RemoteError(503, "no data folder")
        folder = Path(data_dir) / REMOTE_CACHE_DIR / str(int(rec["file_id"]))
        folder.mkdir(parents=True, exist_ok=True)
        sig = (rec.get("probe_signature") or "").replace(":", "_")
        out = folder / ("sub_%d_%s.vtt" % (sub_index, sig))
        if out.is_file() and out.stat().st_size > 0:
            return out
        tmp = out.with_suffix(".tmp")
        args = [self.ffmpeg(), "-hide_banner", "-loglevel", "error",
                "-nostdin", "-i", rec["path"], "-map", "0:s:%d" % sub_index,
                "-f", "webvtt", "-y", str(tmp)]
        try:
            subprocess.run(args, check=True, timeout=600,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=_no_window())
        except Exception as exc:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise RemoteError(500, "could not extract subtitles: %s" % exc)
        tmp.replace(out)
        return out


def _ints(text: str) -> list[int]:
    out = []
    for part in str(text or "").split(","):
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
    return out


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0


# ============================================================ the handler

class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Cinema-Remote/%d" % WIRE_VERSION
    timeout = 30

    # -------------------------------------------------------------- plumbing
    def log_message(self, fmt, *args):   # noqa: D401 — silence the default
        return

    @property
    def remote(self) -> RemoteServer:
        return self.server.remote

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers",
                         "%s, Content-Type, Range" % TOKEN_HEADER)
        self.send_header("Access-Control-Allow-Methods",
                         "GET, POST, OPTIONS")
        self.send_header("Access-Control-Expose-Headers",
                         "Content-Range, Accept-Ranges, Content-Length, ETag")

    def _json(self, status: int, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status: int, message: str):
        self._json(status, {"error": message})

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_JSON_BODY:
            raise RemoteError(413, "body too large")
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise RemoteError(400, "bad JSON")
        return data if isinstance(data, dict) else {}

    def _token(self, q: dict) -> str:
        return (self.headers.get(TOKEN_HEADER) or (q.get("token") or [""])[0]
                or "")

    def do_OPTIONS(self):
        self.send_response(HTTPStatus.NO_CONTENT)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    # ------------------------------------------------------------- dispatch
    def _dispatch(self, method: str):
        parts = urlsplit(self.path)
        path = unquote(parts.path)
        q = parse_qs(parts.query, keep_blank_values=True)
        segs = [s for s in path.split("/") if s]
        api = _Api(self.remote)
        try:
            paired = self.remote.token_ok(self._token(q))
            if segs == ["hello"] and method == "GET":
                return self._json(200, api.hello(paired))
            if segs == ["pair"] and method == "POST":
                body = self._read_json()
                token = self.remote.try_pair(str(body.get("code") or ""),
                                             str(body.get("device_name") or ""))
                if token is None:
                    time.sleep(PAIR_FAIL_DELAY_S)
                    return self._error(403, "wrong code")
                return self._json(200, {"token": token,
                                        "name": self.remote.name(),
                                        "wire": WIRE_VERSION})
            if not paired:
                return self._error(401, "not paired")
            handler = self._route(method, segs)
            if handler is None:
                return self._error(404, "no such endpoint")
            return handler(api, segs, q)
        except RemoteError as exc:
            return self._error(exc.status, exc.message)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:                 # noqa: BLE001 — reported
            traceback.print_exc()
            try:
                return self._error(500, "%s: %s" % (type(exc).__name__, exc))
            except Exception:
                return

    def _route(self, method: str, segs: list):
        head = segs[0] if segs else ""
        if method == "GET":
            table = {
                "state": self._get_state, "events": self._get_events,
                "home": self._get_home, "explore": self._get_explore,
                "rail": self._get_rail, "title": self._get_title,
                "person": self._get_person, "suggest": self._get_suggest,
                "log": self._get_log, "choose": self._get_choose,
                "still": self._get_still, "media": self._get_media,
                "modify": self._get_modify,
            }
        else:
            table = {
                "title": self._post_title, "playback": self._post_playback,
                "position": self._post_simple("position"),
                "entry-finished": self._post_simple("entry_finished"),
                "track": self._post_simple("track_chosen"),
                "watchlist": self._post_simple("watchlist"),
                "tag": self._post_simple("tag"),
                "account": self._post_simple("account"),
                "top4": self._post_simple("top4"),
                "subtitle": self._post_simple("subtitle"),
                "log": self._post_simple("log_write"),
            }
        return table.get(head)

    # ------------------------------------------------------------ GET routes
    def _get_state(self, api, segs, q):
        self._json(200, api.state())

    def _get_home(self, api, segs, q):
        self._json(200, api.home())

    def _get_explore(self, api, segs, q):
        if len(segs) == 2 and segs[1] == "options":
            def work():
                query, *_r, options = api._explore_query(q)
                return {"options": options}
            return self._json(200, self.remote.on_gui(work))
        self._json(200, api.explore(q))

    def _get_rail(self, api, segs, q):
        self._json(200, api.rail(q))

    def _get_title(self, api, segs, q):
        if len(segs) == 2:
            return self._json(200, api.title(segs[1], q))
        if len(segs) == 3 and segs[2] == "strip":
            return self._json(200, api.strip(segs[1], q))
        self._error(404, "no such endpoint")

    def _get_person(self, api, segs, q):
        if len(segs) != 2:
            return self._error(404, "no such endpoint")
        self._json(200, api.person(segs[1]))

    def _get_suggest(self, api, segs, q):
        self._json(200, api.suggest(q))

    def _get_modify(self, api, segs, q):
        if len(segs) != 2:
            return self._error(404, "no such endpoint")
        self._json(200, api.modify_rows(segs[1], q))

    def _get_choose(self, api, segs, q):
        self._json(200, api.choose(q))

    def _get_log(self, api, segs, q):
        if len(segs) == 2 and segs[1] == "entry":
            return self._json(200, api.log_entry(q))
        self._json(200, api.log_page(q))

    def _get_events(self, api, segs, q):
        """Server-sent events: one line per change, a keepalive comment every
        fifteen seconds, ``Connection: close``.  The client re-reads."""
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        remote = self.remote
        last = None
        gen = remote._generation
        while remote.is_raised() and remote._generation == gen:
            with remote._rev_cv:
                if remote._revs != last:
                    payload = dict(remote._revs)
                else:
                    remote._rev_cv.wait(15.0)
                    payload = dict(remote._revs) if remote._revs != last else None
            try:
                if payload is not None:
                    self.wfile.write(("data: %s\n\n"
                                      % json.dumps(payload)).encode("utf-8"))
                    last = payload
                else:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return
        self.close_connection = True

    # -------------------------------------------------------------- stills
    def _get_still(self, api, segs, q):
        if len(segs) != 3 or not segs[1].isdigit():
            return self._error(404, "no such still")
        name = segs[2]
        ok = (name.endswith(".jpg") and "/" not in name and ".." not in name
              and (name.startswith(_STILL_NAME)
                   or name[:-4].isdigit()))
        if not ok:
            return self._error(404, "no such still")
        path = stills.still_dir(int(segs[1]), api.data_dir()) / name
        self._send_file(path, "image/jpeg", cache="private, max-age=600")

    def _send_file(self, path: Path, ctype: str, cache: str = "no-store"):
        try:
            st = path.stat()
        except OSError:
            return self._error(404, "not on disk")
        etag = '"%d-%d"' % (st.st_size, st.st_mtime_ns)
        if self.headers.get("If-None-Match") == etag:
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self._cors()
            self.send_header("ETag", etag)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(st.st_size))
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache)
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as fh:
            shutil.copyfileobj(fh, self.wfile, CHUNK)

    # --------------------------------------------------------------- media
    def _get_media(self, api, segs, q):
        if len(segs) < 3 or not segs[1].isdigit():
            return self._error(404, "no such endpoint")
        file_id = int(segs[1])
        what = segs[2]
        if what == "info":
            return self._json(200, api.media_info(file_id))
        rec = api.file_record(file_id)
        if rec.get("presence") != "present" or not os.path.isfile(rec["path"]):
            return self._error(404, "the file is not reachable right now")
        if what == "direct":
            return self._send_range(rec)
        if what == "stream.mp4":
            t = float((q.get("t") or ["0"])[0] or 0)
            audio = int((q.get("a") or ["-1"])[0] or -1)
            max_h = int((q.get("h") or ["0"])[0] or 0)
            return self._send_stream(api, rec, max(0.0, t), audio, max_h)
        if what == "subs" and len(segs) == 4 and segs[3].endswith(".vtt"):
            index = segs[3][:-4]
            if not index.isdigit():
                return self._error(404, "no such subtitle track")
            path = api.subtitle_vtt(rec, int(index))
            return self._send_file(path, "text/vtt; charset=utf-8",
                                   cache="private, max-age=3600")
        self._error(404, "no such endpoint")

    def _send_range(self, rec: dict):
        """The ``direct`` path: bytes as they are, with Range."""
        path = rec["path"]
        size = os.path.getsize(path)
        ctype = mimetypes.guess_type(path)[0] or "video/mp4"
        if (rec.get("container") or "").lower().find("mp4") >= 0:
            ctype = "video/mp4"
        start, end = 0, size - 1
        header = self.headers.get("Range")
        partial = False
        if header and header.startswith("bytes="):
            spec = header[6:].split(",")[0].strip()
            a, _, b = spec.partition("-")
            try:
                if a:
                    start = int(a)
                    end = int(b) if b else size - 1
                else:
                    tail = int(b)
                    start = max(0, size - tail)
            except ValueError:
                start, end = 0, size - 1
            end = min(end, size - 1)
            if start > end or start >= size:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self._cors()
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            partial = True
        length = end - start + 1
        self.send_response(HTTPStatus.PARTIAL_CONTENT if partial else 200)
        self._cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if partial:
            self.send_header("Content-Range",
                             "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as fh:
            fh.seek(start)
            left = length
            while left > 0:
                chunk = fh.read(min(CHUNK, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def _send_stream(self, api, rec: dict, t: float, audio: int,
                     max_h: int = 0):
        """The ``remux``/``transcode`` paths: ffmpeg's stdout, straight
        through, no length, connection closed at the end.  The client
        keeps the clock (``t`` + the element's own time)."""
        args = api.stream_args(rec, t, audio, max_h)
        try:
            proc = subprocess.Popen(args, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL,
                                    creationflags=_no_window())
        except OSError as exc:
            return self._error(500, "ffmpeg would not start: %s" % exc)
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Cinema-Start", "%.3f" % t)
        self.end_headers()
        self.close_connection = True
        # The idle guard — STREAM_IDLE_S, not the request timeout.  Every
        # write below is ``sendall`` on this socket, and a socket timeout is
        # the whole of what ends a stream the client has stopped taking.
        self.connection.settimeout(STREAM_IDLE_S)
        try:
            while True:
                # read1, not read: read(n) on a pipe blocks until n bytes or
                # EOF, so a 256 KiB chunk of a low-bitrate stream sat in the
                # buffer for seconds before the first byte reached the
                # element (measured 2026-09-06: a 500 kb/s stream sent 1.3 KB
                # in eight seconds). read1 hands over whatever ffmpeg has
                # written, up to CHUNK, the moment it is there.
                chunk = proc.stdout.read1(CHUNK)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass

    # ----------------------------------------------------------- POST routes
    def _post_title(self, api, segs, q):
        body = self._read_json()
        if len(segs) == 4 and segs[2] == "strip" and segs[3] == "bin":
            return self._json(200, api.bin_still(segs[1], body))
        if len(segs) == 3 and segs[2] == "picture":
            return self._json(200, api.use_as_picture(segs[1], body))
        self._error(404, "no such endpoint")

    def _post_playback(self, api, segs, q):
        body = self._read_json()
        media_id = str(body.get("media_id") or (segs[1] if len(segs) > 1 else ""))
        self._json(200, api.playback(media_id, body))

    def _post_simple(self, name: str):
        def handler(api, segs, q):
            body = self._read_json()
            self._json(200, getattr(api, name)(body))
        return handler
