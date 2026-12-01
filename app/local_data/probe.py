"""Probe -- run ``ffprobe`` over every file that needs it.

**ffprobe is required, and its absence is a preflight failure.**  It is not
present on Windows by default, and **VLC does not ship it** -- the libav\\*
libraries are compiled into libVLC but there is no ``ffprobe.exe`` anywhere in
its folder, so having the player installed proves nothing.  The alternative was
reading metadata through ``AppContext.vlc_instance``, which is rejected: libVLC
parses in-process, so one malformed file takes the whole app down with it,
where ffprobe is a separate process per file -- isolated, killable, and its
failure is an exit code.

**It has to be parallel.**  A single ffprobe costs roughly 30-80 ms, so twenty
thousand files is ten to twenty-five minutes serially.  A bounded pool fixes
it, and threads are the right tool here for once: every worker sits blocked on
a subprocess, so the GIL is never contended.  SQLite writes stay on the calling
thread as futures complete -- a connection is not safe to share across threads,
and there is no reason to try.

Three details that are cheap now and expensive to retrofit:

* ``CREATE_NO_WINDOW`` on Windows, or twenty thousand console windows flash
  past over several minutes.
* A per-file timeout, so one corrupt file cannot wedge the pool.
* ``-v error``, so a warning about a broken index cannot land in the JSON.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

from . import schema, store
from .config import Config
from .protocol import Cancelled

#: Suppresses the console window each subprocess would otherwise flash on
#: Windows.  Zero elsewhere, so the flag can be passed unconditionally.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

#: Where ffprobe is looked for, in order, before giving up.  The config path
#: wins so a user with a portable copy never has to touch PATH.
_WINDOWS_GUESSES = (
    r"C:\ffmpeg\bin\ffprobe.exe",
    r"C:\Program Files\ffmpeg\bin\ffprobe.exe",
    r"C:\ProgramData\chocolatey\bin\ffprobe.exe",
)

INSTALL_HINT = (
    "ffprobe was not found. It ships with FFmpeg (https://ffmpeg.org/download.html); "
    "put ffprobe.exe on PATH, drop it in the Cinéma data folder's bin\\ subfolder, "
    "or set probe.ffprobe in config.json. Installing VLC does not provide it."
)


class ProbeUnavailable(RuntimeError):
    """ffprobe could not be found.  Carries a sentence fit to show a user."""


def find_ffprobe(cfg: Config, data_dir: Path) -> str:
    """Locate ffprobe, or raise with an explanation.

    Raising here rather than per-file is the whole point: a missing tool is one
    message at the start of the run, not twenty thousand identical failures
    that each look like a broken file.
    """
    if cfg.ffprobe_path:
        p = Path(cfg.ffprobe_path).expanduser()
        if p.is_file():
            return str(p)
        raise ProbeUnavailable(
            f"config.json points probe.ffprobe at {p}, which is not there. "
            + INSTALL_HINT
        )

    bundled = data_dir / "bin" / ("ffprobe.exe" if sys.platform == "win32" else "ffprobe")
    if bundled.is_file():
        return str(bundled)

    found = shutil.which("ffprobe")
    if found:
        return found

    if sys.platform == "win32":
        for guess in _WINDOWS_GUESSES:
            if os.path.isfile(guess):
                return guess

    raise ProbeUnavailable(INSTALL_HINT)


def ffprobe_version(exe: str) -> str:
    try:
        out = subprocess.run([exe, "-version"], capture_output=True, text=True,
                             timeout=15, creationflags=_NO_WINDOW)
        return (out.stdout or "").splitlines()[0].strip() if out.stdout else "unknown"
    except Exception:                                    # noqa: BLE001
        return "unknown"


# ------------------------------------------------------------------ one file

def probe_one(exe: str, path: Path, timeout_s: int) -> tuple[str, dict | None, str]:
    """Run ffprobe on one file.  Returns ``(status, parsed_json, error)``.

    Never raises: a stage that dies because one file is broken is worse than a
    stage that records the breakage and carries on.
    """
    argv = [exe, "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", "--", str(path)]
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=timeout_s,
                              creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return "timeout", None, f"ffprobe did not finish within {timeout_s}s"
    except OSError as exc:
        return "failed", None, f"could not run ffprobe: {exc}"

    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", "replace").strip()
        return "unreadable", None, err[:500] or f"ffprobe exit {proc.returncode}"

    try:
        data = json.loads((proc.stdout or b"").decode("utf-8", "replace"))
    except ValueError as exc:
        return "failed", None, f"ffprobe output was not JSON: {exc}"
    if not isinstance(data, dict):
        return "failed", None, "ffprobe output was not an object"
    return "ok", data, ""


# ------------------------------------------------------------------ parsing

def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fps(rate: str | None) -> float | None:
    """``"24000/1001"`` -> 23.976.  ffprobe reports a rational, not a number."""
    if not rate or "/" not in str(rate):
        return _as_float(rate)
    num, _, den = str(rate).partition("/")
    n, d = _as_float(num), _as_float(den)
    if not n or not d:
        return None
    return round(n / d, 3)


def _hdr_format(stream: dict) -> str | None:
    """Best-effort HDR flavour from the transfer curve and side data.

    Deliberately shallow.  The full ffprobe JSON is kept in
    ``local_probe_raw``, so a better rule can be applied later without going
    back to the disk.
    """
    for side in stream.get("side_data_list") or []:
        kind = str(side.get("side_data_type", "")).lower()
        if "dolby vision" in kind or "dovi" in kind:
            return "dolby_vision"
    transfer = str(stream.get("color_transfer") or "").lower()
    if transfer == "smpte2084":
        return "hdr10"
    if transfer in ("arib-std-b67", "arib_std_b67"):
        return "hlg"
    return None


def parse(data: dict) -> tuple[dict, list[dict]]:
    """ffprobe JSON -> (columns for ``local_file``, rows for ``local_stream``).

    **Raw facts only.**  ``width`` and ``height`` are stored as reported;
    ``resolution_class`` is derived from them here but can be recomputed by an
    ``UPDATE`` if the rule changes, without re-probing anything.
    """
    fmt = data.get("format") or {}
    streams = data.get("streams") or []

    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]

    def lang_of(s: dict) -> str:
        return str((s.get("tags") or {}).get("language") or "").strip().lower()

    width = _as_int(video.get("width")) if video else None
    height = _as_int(video.get("height")) if video else None

    columns = {
        "duration_s": _as_float(fmt.get("duration")),
        "container": str(fmt.get("format_name") or "") or None,
        "bitrate_bps": _as_int(fmt.get("bit_rate")),
        "video_codec": str(video.get("codec_name") or "") or None if video else None,
        "width": width,
        "height": height,
        "fps": _fps(video.get("avg_frame_rate")) if video else None,
        "bit_depth": _as_int(video.get("bits_per_raw_sample")) if video else None,
        "hdr_format": _hdr_format(video) if video else None,
        "audio_count": len(audio),
        "audio_langs": ",".join(sorted({l for l in map(lang_of, audio) if l})) or None,
        "subtitle_count": len(subs),
        "subtitle_langs": ",".join(sorted({l for l in map(lang_of, subs) if l})) or None,
        "resolution_class": schema.resolution_class(width, height),
    }

    rows = []
    for s in streams:
        disp = s.get("disposition") or {}
        rows.append({
            "stream_idx": _as_int(s.get("index")) or 0,
            "stream_type": str(s.get("codec_type") or "other"),
            "codec": str(s.get("codec_name") or "") or None,
            "lang": lang_of(s) or None,
            "stream_title": str((s.get("tags") or {}).get("title") or "") or None,
            "channels": _as_int(s.get("channels")),
            "width": _as_int(s.get("width")),
            "height": _as_int(s.get("height")),
            "is_default": 1 if disp.get("default") else 0,
            "is_forced": 1 if disp.get("forced") else 0,
        })
    return columns, rows


# --------------------------------------------------------------------- stage

def reclassify(conn: sqlite3.Connection) -> int:
    """Re-derive ``resolution_class`` from the stored ``width`` and ``height``
    for every probed row, and return how many changed.

    This is the UPDATE that `schema.RESOLUTION_STEPS` promises: the class is
    derived, the axes are raw, so a change to the rule is applied here on the
    next Probe -- **including a Probe with nothing to probe**, which is the
    common case after a rule change on a library that has not moved.  Without
    it a corrected rule would reach only files probed after the correction,
    and the 1,228 files the 2026-09-02 rule change was made for would have
    stayed wrong until someone pressed Re-probe all.
    """
    rows = conn.execute(
        "SELECT file_id, width, height, resolution_class FROM local_file "
        "WHERE probe_status = 'ok'").fetchall()
    changed = [(schema.resolution_class(w, h), fid)
               for fid, w, h, current in rows
               if schema.resolution_class(w, h) != current]
    if changed:
        with conn:
            conn.executemany(
                "UPDATE local_file SET resolution_class = ? WHERE file_id = ?",
                changed)
    return len(changed)


def plan(conn: sqlite3.Connection, force: bool = False) -> list[sqlite3.Row]:
    """Which files need probing.

    ``probe_signature`` is the whole mechanism: Scan updates ``size_bytes`` and
    ``mtime_ns`` when a file changes and deliberately leaves the signature
    alone, so the mismatch here is what schedules a re-probe.  Scan never has
    to know that probing exists.
    """
    if force:
        sql = ("SELECT file_id, root_id, rel_path, size_bytes, mtime_ns "
               "FROM local_file WHERE presence = 'present'")
    else:
        sql = ("SELECT file_id, root_id, rel_path, size_bytes, mtime_ns "
               "FROM local_file WHERE presence = 'present' "
               "  AND (probe_status IS NULL "
               "       OR probe_signature IS NULL "
               "       OR probe_signature <> (size_bytes || ':' || mtime_ns))")
    return conn.execute(sql).fetchall()


def run(conn: sqlite3.Connection, cfg: Config, exe: str, todo: list[sqlite3.Row],
        root_paths: dict[str, Path],
        report_progress: Callable[[int, int, str], None] | None = None,
        report_log: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None) -> dict[str, int]:
    """Probe every file in ``todo``.  Returns per-status counts."""
    counts = {"ok": 0, "failed": 0, "timeout": 0, "unreadable": 0, "gone": 0}
    total = len(todo)
    if not total:
        return counts

    done = 0
    pending_commit = 0
    conn.execute("BEGIN")

    with ThreadPoolExecutor(max_workers=cfg.probe_jobs) as pool:
        futures = {}
        for row in todo:
            root = root_paths.get(row["root_id"])
            if root is None:
                counts["gone"] += 1
                continue
            full = root / row["rel_path"]
            futures[pool.submit(probe_one, exe, full, cfg.probe_timeout_s)] = row

        for future in as_completed(futures):
            row = futures[future]
            if should_cancel and should_cancel():
                conn.execute("COMMIT")
                for f in futures:
                    f.cancel()
                raise Cancelled()

            status, data, error = future.result()
            _write_one(conn, row, status, data, error)
            counts[status] = counts.get(status, 0) + 1

            done += 1
            pending_commit += 1
            if pending_commit >= 200:
                conn.execute("COMMIT")
                conn.execute("BEGIN")
                pending_commit = 0
            if report_progress:
                report_progress(done, total, Path(row["rel_path"]).name)

    conn.execute("COMMIT")
    store.set_local_meta(conn, last_probe_at=store.utc_now(),
                         ffprobe_version=ffprobe_version(exe))
    if report_log and counts.get("unreadable"):
        report_log(f"{counts['unreadable']:,} file(s) ffprobe could not read — "
                   f"see local_file.probe_error")
    return counts


def _write_one(conn: sqlite3.Connection, row: sqlite3.Row, status: str,
               data: dict | None, error: str) -> None:
    file_id = row["file_id"]
    signature = f"{row['size_bytes']}:{row['mtime_ns']}"

    if status != "ok" or data is None:
        conn.execute(
            "UPDATE local_file SET probe_status = ?, probe_signature = ?, "
            "probed_at = ?, probe_error = ? WHERE file_id = ?",
            (status, signature, store.utc_now(), error[:500] or None, file_id),
        )
        return

    columns, streams = parse(data)
    sets = ", ".join(f"{k} = ?" for k in columns)
    conn.execute(
        f"UPDATE local_file SET {sets}, probe_status = 'ok', probe_signature = ?, "
        f"probed_at = ?, probe_error = NULL WHERE file_id = ?",
        (*columns.values(), signature, store.utc_now(), file_id),
    )

    conn.execute("DELETE FROM local_stream WHERE file_id = ?", (file_id,))
    if streams:
        conn.executemany(
            "INSERT OR REPLACE INTO local_stream "
            "(file_id, stream_idx, stream_type, codec, lang, stream_title, "
            " channels, width, height, is_default, is_forced) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(file_id, s["stream_idx"], s["stream_type"], s["codec"], s["lang"],
              s["stream_title"], s["channels"], s["width"], s["height"],
              s["is_default"], s["is_forced"]) for s in streams],
        )

    # The insurance policy: keep what ffprobe said, compressed, so a future
    # question about this file is a re-parse rather than another disk walk.
    blob = zlib.compress(json.dumps(data, separators=(",", ":")).encode("utf-8"), 6)
    conn.execute(
        "INSERT OR REPLACE INTO local_probe_raw (file_id, ffprobe_json_z) VALUES (?,?)",
        (file_id, blob),
    )
