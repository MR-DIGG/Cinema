"""The child process.  ``python -m app.online_data.worker``

Runs the whole pipeline and narrates it on stdout.  Imports no Qt, holds no
window, and can be run from a terminal on its own -- which is the intended
way to debug a build that went wrong, because the readout in the app shows
exactly the same lines.

    python -m app.online_data.worker              # a real run
    python -m app.online_data.worker --offline    # cache only, no network
    python -m app.online_data.worker --data-dir D # somewhere other than
                                                  # %LOCALAPPDATA%\\Cinéma

Exit codes are part of the contract with the parent:

    0  finished
    1  failed
    2  cancelled

**Resume is tracked per step, in ``build/state.json``.**  A step records
itself only after it has committed, so an interrupted step is always re-run
and never half-counted.  Downloads resume at the byte (``net.download``);
everything else resumes at the step.

**Cancellation is a flag set by a reader thread on stdin.**  A thread in the
child is free -- there is no event loop here to protect -- and it means the
long loops can check a boolean instead of polling a pipe.  Every loop that
can run for more than a second or so checks it.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import traceback
from pathlib import Path

from . import assemble, imdb, net, paths, protocol, schema, wikidata
from .protocol import Emitter, JobState


# ------------------------------------------------------------ cancellation

class CancelFlag:
    """Set from stdin by a reader thread; read by every long loop."""

    def __init__(self) -> None:
        self._set = threading.Event()

    def __call__(self) -> bool:
        return self._set.is_set()

    def set(self) -> None:
        self._set.set()

    def watch_stdin(self) -> None:
        """Daemon-read stdin, waiting for a ``cancel`` message.

        Daemon so a child that finishes normally is not held open by a thread
        blocked on a read that will never return.

        **End of input is not cancellation.**  It is tempting -- a closed
        stdin usually means the parent is gone -- but it also happens every
        time the worker is run from a script or with stdin redirected from
        ``/dev/null``, and a cancel-on-EOF makes those runs stop before they
        start.  Only an explicit message cancels; a parent that means it
        sends one, and ``job.py`` kills the child if it is ignored.
        """
        def loop() -> None:
            try:
                for line in sys.stdin:
                    msg = protocol.decode(line)
                    if msg and msg.get("t") == protocol.CANCEL:
                        self.set()
                        return
            except Exception:                      # noqa: BLE001
                pass

        threading.Thread(target=loop, name="cancel-watch", daemon=True).start()


# ------------------------------------------------------------------- state

class RunState:
    """Which steps have completed, persisted between runs."""

    def __init__(self, path: Path) -> None:
        self._path = path
        try:
            self._data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            self._data = {}
        self._data.setdefault("completed", {})

    def done(self, key: str) -> bool:
        return key in self._data["completed"]

    def mark(self, key: str, **detail: object) -> None:
        self._data["completed"][key] = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **detail
        }
        self._flush()

    def clear(self) -> None:
        self._data["completed"] = {}
        self._flush()

    def _flush(self) -> None:
        try:
            self._path.write_text(
                json.dumps(self._data, indent=1), encoding="utf-8"
            )
        except OSError:
            pass          # a lost resume marker costs time, not correctness


# ------------------------------------------------------------------ the run

class Build:
    def __init__(self, args: argparse.Namespace) -> None:
        self.em = Emitter()
        self.cancel = CancelFlag()
        self.offline = args.offline

        if args.data_dir:
            root = Path(args.data_dir).expanduser().resolve()
            root.mkdir(parents=True, exist_ok=True)
            self.root = root
            self.cache = root / "cache"
            self.build = root / "build" / "online_data.build"
            self.live = root / "online_data.db"
            self.state_path = root / "build" / "state.json"
            self.build.parent.mkdir(parents=True, exist_ok=True)
        else:
            self.root = paths.data_dir()
            self.cache = paths.cache_dir(create=True)
            self.build = paths.build_db()
            self.live = paths.online_data_db()
            self.state_path = paths.state_file()

        self.state = RunState(self.state_path)
        self.conn = None

    # -- helpers ----------------------------------------------------------
    def _check(self) -> None:
        if self.cancel():
            raise net.Cancelled()

    def _bytes_progress(self, key: str, label: str):
        def report(done: int, total: int | None) -> None:
            self.em.progress(key, done, total, unit="bytes", note=label)
        return report

    def _rows_progress(self, key: str, label: str, total: int):
        def report(done: int, pos: int) -> None:
            self.em.progress(key, done, None, unit="rows",
                             note=f"{label} · {pos * 100 // total if total else 0}%")
        return report

    # -- steps ------------------------------------------------------------
    def preflight(self) -> None:
        self.em.step(protocol.STEP_PREFLIGHT, protocol.START)
        need = imdb.ESTIMATED_DB_BYTES
        free = paths.free_bytes(self.root)
        self.em.log(
            f"{free / 2**30:.1f} GB free · this build needs roughly "
            f"{need / 2**30:.1f} GB"
        )
        if free < need:
            raise RuntimeError(
                f"not enough disk space: {free / 2**30:.1f} GB free, "
                f"about {need / 2**30:.1f} GB needed on {self.root.drive or self.root}"
            )
        self.em.log(f"data folder: {self.root}")
        self.em.step(protocol.STEP_PREFLIGHT, protocol.END)

    def fetch_imdb(self) -> None:
        self.em.step(protocol.STEP_IMDB_FETCH, protocol.START)
        into = self.cache / "imdb"
        for ds in imdb.DATASETS:
            self._check()
            key = f"fetch:{ds.name}"
            dest = into / ds.name
            if self.offline:
                if not dest.exists():
                    raise RuntimeError(f"--offline and {dest} is not cached")
                self.em.log(f"{ds.name}: using cached copy")
                continue
            self.em.log(f"{ds.name}: checking")
            meta = imdb.fetch(
                ds, into,
                on_progress=self._bytes_progress(protocol.STEP_IMDB_FETCH, ds.name),
                should_cancel=self.cancel,
            )
            self.em.log(
                f"{ds.name}: "
                + ("unchanged, cached copy kept" if meta.get("reused")
                   else f"{dest.stat().st_size / 2**20:.0f} MB downloaded")
            )
            self.state.mark(key, reused=bool(meta.get("reused")))
        self.em.step(protocol.STEP_IMDB_FETCH, protocol.END)

    def load_imdb(self) -> None:
        self.em.step(protocol.STEP_IMDB_LOAD, protocol.START)
        into = self.cache / "imdb"
        for ds in imdb.DATASETS:
            self._check()
            key = f"load:{ds.name}"
            if self.state.done(key):
                self.em.log(f"{ds.name}: already loaded")
                continue
            path = into / ds.name
            size = path.stat().st_size
            self.em.log(f"{ds.name}: reading")
            n = imdb.load(
                self.conn, ds, path,
                on_progress=self._rows_progress(
                    protocol.STEP_IMDB_LOAD, ds.name, size),
                should_cancel=self.cancel,
            )
            assemble.record_source(
                self.conn, "imdb", ds.name, net.read_meta(path), n)
            self.em.log(f"{ds.name}: {n:,} rows")
            self.state.mark(key, rows=n)
        self.em.step(protocol.STEP_IMDB_LOAD, protocol.END)

    def fetch_wikidata(self) -> None:
        self.em.step(protocol.STEP_WIKIDATA_FETCH, protocol.START)
        into = self.cache / "wikidata"
        for g in wikidata.GROUPS:
            self._check()
            key = f"wdfetch:{g.key}"
            dest = into / g.filename
            if self.offline:
                if not dest.exists():
                    raise RuntimeError(f"--offline and {dest} is not cached")
                self.em.log(f"{g.label}: using cached copy")
                continue
            if self.state.done(key) and dest.exists():
                self.em.log(f"{g.label}: already fetched")
                continue
            self.em.log(f"{g.label}: querying")
            wikidata.fetch(
                g, into,
                on_progress=self._bytes_progress(
                    protocol.STEP_WIKIDATA_FETCH, g.label),
                should_cancel=self.cancel,
                on_note=self.em.log,
            )
            self.em.log(f"{g.label}: {dest.stat().st_size / 2**20:.1f} MB")
            self.state.mark(key)
        self.em.step(protocol.STEP_WIKIDATA_FETCH, protocol.END)

    def load_wikidata(self) -> None:
        self.em.step(protocol.STEP_WIKIDATA_LOAD, protocol.START)
        into = self.cache / "wikidata"
        for g in wikidata.GROUPS:
            self._check()
            key = f"wdload:{g.key}"
            if self.state.done(key):
                self.em.log(f"{g.label}: already loaded")
                continue
            path = into / g.filename
            size = path.stat().st_size
            n = wikidata.load(
                self.conn, g, path,
                on_progress=self._rows_progress(
                    protocol.STEP_WIKIDATA_LOAD, g.label, size),
                should_cancel=self.cancel,
            )
            assemble.record_source(
                self.conn, "wikidata", g.key, net.read_meta(path), n)
            self.em.log(f"{g.label}: {n:,} rows")
            self.state.mark(key, rows=n)
        self.em.step(protocol.STEP_WIKIDATA_LOAD, protocol.END)

    def assemble_db(self) -> None:
        # Named for the step, with ``_db`` appended: a bare ``assemble`` here
        # would read as though it shadowed the module it calls into.
        self.em.step(protocol.STEP_ASSEMBLE, protocol.START)
        say = self.em.log
        self._check()
        # Before `media`, because `media` joins it. Joining `wd_item` directly
        # multiplies a title by however many Wikidata items share its IMDb id
        # — see `assemble.build_wd_primary_item`.
        assemble.build_wd_primary_item(self.conn, say)
        self._check()
        assemble.build_title_genre(self.conn, say)
        self._check()
        assemble.build_media(self.conn, say)
        self._check()
        assemble.build_category(self.conn, say)
        self._check()
        assemble.create_indices(self.conn, say)
        assemble.create_views(self.conn)
        assemble.stamp(
            self.conn,
            schema_version=protocol.PROTOCOL_VERSION,
            imdb_source=imdb.BASE_URL,
            wikidata_endpoint=wikidata.ENDPOINTS[0],
            titles=self.conn.execute("SELECT count(*) FROM media").fetchone()[0],
        )
        self.em.step(protocol.STEP_ASSEMBLE, protocol.END)

    def publish(self) -> int:
        self.em.step(protocol.STEP_PUBLISH, protocol.START)
        self.conn.close()
        self.conn = None
        size = assemble.publish(self.build, self.live, self.em.log)
        # The build finished, so the resume markers describe a database that
        # no longer exists at that path.  Clearing them makes the next press a
        # clean revalidate-and-rebuild rather than a no-op.
        self.state.clear()
        self.em.step(protocol.STEP_PUBLISH, protocol.END)
        return size

    # -- driver ------------------------------------------------------------
    def run(self) -> int:
        self.cancel.watch_stdin()
        self.em.state(JobState.RUNNING, steps=list(protocol.STEP_ORDER),
                      labels=protocol.STEP_LABELS)
        try:
            self.preflight()
            self.conn = assemble.connect(self.build, build=True)
            self.fetch_imdb()
            self.load_imdb()
            self.fetch_wikidata()
            self.load_wikidata()
            self.assemble_db()
            size = self.publish()
        except net.Cancelled:
            self._close()
            self.em.state(JobState.CANCELLED)
            self.em.done(False, cancelled=True)
            return 2
        except Exception as exc:                    # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            self._close()
            self.em.error(f"{type(exc).__name__}: {exc}")
            self.em.state(JobState.FAILED)
            self.em.done(False)
            return 1
        self.em.state(JobState.FINISHED)
        self.em.done(True, db=str(self.live), bytes=size)
        return 0

    def _close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            finally:
                self.conn = None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="app.online_data.worker")
    ap.add_argument("--offline", action="store_true",
                    help="use only what is already cached; never hit the network")
    ap.add_argument("--data-dir", default=None,
                    help="override the data folder (testing)")
    ap.add_argument("--print-queries", action="store_true",
                    help="print the SPARQL and exit; paste one into "
                         "https://qlever.cs.uni-freiburg.de/wikidata to check "
                         "it before committing to a long run")
    args = ap.parse_args(argv)

    if args.print_queries:
        for g in wikidata.GROUPS:
            print(f"# ---- {g.key}: {g.label} " + "-" * 30)
            print(g.sparql, "\nLIMIT 10\n")
        return 0

    protocol.configure_stdio()
    return Build(args).run()


if __name__ == "__main__":
    sys.exit(main())
