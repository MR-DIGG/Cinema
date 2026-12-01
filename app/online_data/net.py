"""HTTP, with stdlib only.

``urllib.request`` rather than ``requests`` so ``requirements.txt`` stays at
two lines.  The app already asks the user to install PySide6 and a VLC
runtime; a third install to download a file is not worth it.

Everything here is written for *resumable* transfers, because the IMDb pull
is gigabytes over a connection that will drop at least once.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Iterable

# Wikimedia and QLever both ask for a User-Agent that identifies the client
# and offers a way to be contacted; an anonymous or spoofed one is what gets
# a tool rate-limited or blocked.  The policy accepts a URL or a mailto:, and
# whatever is here is sent to every server this module talks to -- so it is a
# deliberately public address, changed with the app's owner and not with a
# release.
# https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy
APP_UA_NAME = "Cinema-OnlineData"
APP_UA_VERSION = "0.1.0"
CONTACT = "mailto:iguth2468@gmail.com"
USER_AGENT = f"{APP_UA_NAME}/{APP_UA_VERSION} ({CONTACT}) Python-urllib"

#: How many times a transfer is retried before the step fails.
MAX_RETRIES = 5
#: Base for exponential backoff, in seconds: 2, 4, 8, 16, 32.
BACKOFF_BASE = 2.0
#: Read timeout per socket operation.  Generous: QLever can think for a while
#: before the first byte of a multi-million-row export arrives.
TIMEOUT = 180

_CHUNK = 1 << 20   # 1 MiB

#: How many redirects one request may follow before we call it a loop.
MAX_REDIRECTS = 5

#: Statuses that mean "busy, or briefly broken" rather than "your request is
#: wrong", and so the only ones worth waiting out.  The distinction is not
#: cosmetic: a 400 from a SPARQL engine is a syntax error in a query that will
#: still be wrong in thirty-two seconds, and retrying it five times for each of
#: twelve groups spends six minutes arriving at the message it had in one.
RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})

#: Nothing waits longer than this on a ``Retry-After``, however large it says.
#: A server may ask for an hour; a person watching a readout is not served by
#: a client that silently obeys.
MAX_RETRY_AFTER = 120.0

#: Headers describing the connection or the body framing of the request that
#: has *already been made*.  They belong to that hop and must not travel to a
#: redirect target -- see ``_forwardable_headers``.
_PER_REQUEST_HEADERS = frozenset({"host", "content-length", "connection"})


class TransferError(RuntimeError):
    """A transfer that failed after every retry."""


class Cancelled(Exception):
    """Raised out of a transfer when the parent asked to stop.

    An exception rather than a return code so it unwinds through the parser,
    the batch inserter and the connection without every layer having to
    check and forward a flag.
    """


class _KeepMethodOnRedirect(urllib.request.HTTPRedirectHandler):
    """Follow 307 and 308 on a POST without throwing the body away.

    ``urllib`` will not auto-follow a redirect on a POST unless the status is
    301, 302 or 303 -- and those three it follows by rewriting the request as
    a bodyless GET, which would quietly turn a SPARQL query into a request
    for the endpoint's front page and then fail to parse the HTML.  307 and
    308 mean *same method, same body, new URL*, so they are the two that can
    be followed safely, and urllib declines both.

    This is not hypothetical: the public QLever endpoint moved from
    ``qlever.cs.uni-freiburg.de/api/wikidata`` to ``qlever.dev/api/wikidata``
    and the old host now answers **308**.  Without this handler the whole
    Wikidata step dies instantly with ``HTTP Error 308: Permanent Redirect``.
    Pinning the new URL alone would fix today and break the next time it
    moves; following the redirect fixes it permanently.

    **The headers are filtered, and that filter is the load-bearing part.**
    See ``_forwardable_headers``: carrying them across wholesale is what turned
    this handler from the fix into the fault.
    """

    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if code in (307, 308) and req.data is not None:
            return urllib.request.Request(
                newurl,
                data=req.data,
                headers=_forwardable_headers(req),
                origin_req_host=req.origin_req_host,
                unverifiable=True,
                method=req.get_method(),
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)

    # Python only grew a 308 dispatcher in 3.11; on anything older the status
    # never reaches redirect_request at all and surfaces as a bare HTTPError.
    # Aliasing it onto the 301 path makes the behaviour the same everywhere.
    http_error_308 = urllib.request.HTTPRedirectHandler.http_error_301


def _forwardable_headers(req) -> dict[str, str]:
    """The headers of ``req`` that may follow it to a different URL.

    ``req.headers`` and **not** ``req.header_items()``.  The latter merges in
    the *unredirected* headers, and ``Host`` is one of them: urllib fills Host
    in from the URL only ``if not request.has_header('Host')``, so a copied one
    survives and the redirected POST reaches the new server still addressed to
    the old name.  A name-based virtual host answers that with the same
    redirect, the same thing happens again, urllib's own loop detector fires,
    and the failure reads

        HTTP Error 308: ... would lead to an infinite loop

    which points at the server and not at the six words that caused it.  That
    is exactly how the Wikidata step failed: ``qlever.cs.uni-freiburg.de``
    308s to ``qlever.dev``, and the request arrived there wearing the Freiburg
    Host header.  ``Content-Length`` is dropped for the same reason and
    re-derived from ``data``; ``Connection`` describes a socket that is already
    closed.
    """
    return {k: v for k, v in req.headers.items()
            if k.lower() not in _PER_REQUEST_HEADERS}


def is_retryable(exc: Exception) -> bool:
    """Is waiting and asking again a reasonable answer to ``exc``?

    ``HTTPError`` is checked first because it subclasses both ``URLError`` and
    ``OSError``; without the order, every 4xx would look like a dropped socket
    and be retried.
    """
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in RETRYABLE_STATUS
    return isinstance(exc, (urllib.error.URLError, TimeoutError, OSError))


def retry_delay(attempt: int, exc: Exception | None = None) -> float:
    """Seconds to wait before attempt ``attempt + 1``.  ``attempt`` is 0-based.

    A ``Retry-After`` from the server beats our own guess, but only in its
    numeric form: the header may also carry an HTTP-date, and parsing dates
    from a server whose clock we do not trust to schedule a retry we could
    instead just estimate is more machinery than the case is worth.
    """
    if isinstance(exc, urllib.error.HTTPError) and exc.headers is not None:
        raw = str(exc.headers.get("Retry-After") or "").strip()
        if raw.isdigit():
            return min(float(raw), MAX_RETRY_AFTER)
    return BACKOFF_BASE ** (attempt + 1)


def sleep_cancellable(seconds: float,
                      should_cancel: Callable[[], bool] | None = None,
                      tick: float = 0.25) -> None:
    """Wait, but stay answerable.

    A bare ``time.sleep(32)`` between retries makes Cancel do nothing for half
    a minute, which reads as a hung app -- the readout has already said the
    run is retrying, so the one thing the user is certain of is that something
    should be happening.
    """
    end = time.monotonic() + seconds
    while True:
        if should_cancel is not None and should_cancel():
            raise Cancelled()
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(tick, remaining))


_OPENER = urllib.request.build_opener(_KeepMethodOnRedirect())


def _request(url: str, headers: dict[str, str] | None = None,
             data: bytes | None = None, method: str | None = None):
    hdrs = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    if headers:
        hdrs.update(headers)
    return urllib.request.Request(url, data=data, headers=hdrs, method=method)


def _open(req, timeout: int = TIMEOUT):
    """Every request in this module goes through here, so every request gets
    the redirect handling above.  ``urllib.request.urlopen`` would use the
    global opener and silently lose it."""
    return _OPENER.open(req, timeout=timeout)


def _sidecar(dest: Path) -> Path:
    """Where the ETag / Last-Modified / size for ``dest`` is remembered."""
    return dest.with_name(dest.name + ".meta")


def read_meta(dest: Path) -> dict:
    try:
        return json.loads(_sidecar(dest).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def write_meta(dest: Path, meta: dict) -> None:
    _sidecar(dest).write_text(json.dumps(meta, indent=1), encoding="utf-8")


def download(
    url: str,
    dest: Path,
    on_progress: Callable[[int, int | None], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    revalidate: bool = True,
) -> dict:
    """Fetch ``url`` to ``dest``, resuming and revalidating where possible.

    Returns the sidecar metadata dict, with a ``reused`` flag saying whether
    anything was actually transferred.

    Three separate mechanisms, and they are not the same thing:

    * **Revalidation.**  If a complete copy and its ETag are already on disk,
      a conditional GET asks the server whether it changed.  A ``304`` means
      the cached file stands and no bytes move.  This is what makes pressing
      the button twice in a week cheap.
    * **Resume.**  A partial ``.part`` file is continued with a ``Range``
      header.  IMDb serves the datasets from CloudFront, which honours it.
      A server that ignores the header answers ``200`` instead of ``206``,
      and the partial file is discarded rather than being appended to -- that
      check is the difference between resuming and silently corrupting.
    * **Retry.**  Anything transport-level is retried with exponential
      backoff, and each retry re-enters the resume path, so a drop at 90%
      costs the backoff and not the 90%.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    meta = read_meta(dest)

    # ---- already have it, and the server agrees it is current? -----------
    if revalidate and dest.exists() and (meta.get("etag") or meta.get("last_modified")):
        cond = {}
        if meta.get("etag"):
            cond["If-None-Match"] = meta["etag"]
        if meta.get("last_modified"):
            cond["If-Modified-Since"] = meta["last_modified"]
        try:
            with _open(_request(url, cond)) as r:
                # 200 means it changed; fall through and re-download.
                remote_len = r.headers.get("Content-Length")
                meta_new = _headers_to_meta(r.headers, url)
                r.read(0)
                if remote_len and int(remote_len) == dest.stat().st_size and \
                        meta_new.get("etag") == meta.get("etag"):
                    meta["reused"] = True
                    return meta
        except urllib.error.HTTPError as exc:
            if exc.code == 304:
                meta["reused"] = True
                return meta
            # Anything else: fall through to a normal download.
        except OSError:
            pass

    # ---- transfer, with resume ------------------------------------------
    last_error: Exception | None = None
    for attempt in range(MAX_RETRIES):
        if should_cancel and should_cancel():
            raise Cancelled()
        have = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        try:
            with _open(_request(url, headers)) as r:
                status = getattr(r, "status", r.getcode())
                if have and status != 206:
                    # Range was ignored.  Start over rather than append.
                    have = 0
                    part.unlink(missing_ok=True)
                total = _total_bytes(r.headers, have, status)
                mode = "ab" if (have and status == 206) else "wb"
                done = have if mode == "ab" else 0
                with open(part, mode) as fh:
                    while True:
                        if should_cancel and should_cancel():
                            raise Cancelled()
                        chunk = r.read(_CHUNK)
                        if not chunk:
                            break
                        fh.write(chunk)
                        done += len(chunk)
                        if on_progress:
                            on_progress(done, total)
                meta = _headers_to_meta(r.headers, url)
            part.replace(dest)
            meta["bytes"] = dest.stat().st_size
            meta["reused"] = False
            write_meta(dest, meta)
            return meta
        except Cancelled:
            raise
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            last_error = exc
            if attempt == MAX_RETRIES - 1:
                break
            time.sleep(BACKOFF_BASE ** (attempt + 1))

    raise TransferError(f"{url}: {last_error}")


def _total_bytes(headers, have: int, status: int) -> int | None:
    """Full size of the resource, whether the answer was 200 or 206."""
    if status == 206:
        rng = headers.get("Content-Range", "")
        if "/" in rng:
            tail = rng.rsplit("/", 1)[1].strip()
            if tail.isdigit():
                return int(tail)
        length = headers.get("Content-Length")
        return int(length) + have if length and length.isdigit() else None
    length = headers.get("Content-Length")
    return int(length) if length and length.isdigit() else None


def _headers_to_meta(headers, url: str) -> dict:
    return {
        "url": url,
        "etag": headers.get("ETag"),
        "last_modified": headers.get("Last-Modified"),
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def post_stream(
    url: str,
    fields: dict[str, str],
    accept: str,
    should_cancel: Callable[[], bool] | None = None,
    on_redirect: Callable[[str], None] | None = None,
) -> Iterable[bytes]:
    """POST a form and yield the response body in chunks as it arrives.

    A generator, not a ``read()``, because the Wikidata exports are tens of
    megabytes of TSV and the point of using QLever is that it streams: the
    first rows can be parsed while the server is still producing the last
    ones, and nothing is ever held whole in memory.

    ``on_redirect`` is called with the final URL if it is not the one asked
    for.  A silent redirect is how you end up debugging the wrong host.
    """
    body = urllib.parse.urlencode(fields).encode("utf-8")
    headers = {
        "Accept": accept,
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    }
    req = _request(url, headers, data=body, method="POST")
    with _open(req) as r:
        final = getattr(r, "url", None) or r.geturl()
        if on_redirect is not None and final and final != url:
            on_redirect(final)
        while True:
            if should_cancel and should_cancel():
                raise Cancelled()
            chunk = r.read(_CHUNK)
            if not chunk:
                return
            yield chunk
