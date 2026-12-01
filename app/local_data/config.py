"""``config.json`` -- the root folder list, and the knobs the stages read.

**This is the only file in the whole data folder that cannot be rebuilt from
anything else.**  The catalogue re-downloads, the local index rescans, the
library re-matches; the list of folders the user chose exists nowhere but here.
That is why it is a small JSON file rather than a table inside
``local_data.db``: a scan going wrong must not be able to take the folder list
with it, and a human must be able to open it and see what it says.

Every write is tmp-then-``os.replace``, so a crash mid-save leaves the previous
file rather than half of the new one.

**Root ids are sequential and never derived from the path.**  That is
load-bearing.  ``rel_path`` in ``local_file`` is relative to a root, so
re-pointing a root at a new drive letter must keep every file underneath it
attached to its probe row and its match -- which only works if the id survives
the path change.  A hash-of-path id would change exactly when the repair is
needed and turn a one-line fix into a full re-probe.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

CONFIG_VERSION = 1

#: How many ffprobe subprocesses run at once.  Threads in the child, each
#: blocked on a subprocess, so the GIL is never contended.  Six is a
#: compromise: a spinning disk hates deep parallel random reads, an SSD does
#: not care, and the win over serial is roughly linear up to here.
DEFAULT_PROBE_JOBS = 6

#: Seconds before a single ffprobe run is abandoned.  A corrupt file must not
#: be able to wedge the pool.
DEFAULT_PROBE_TIMEOUT_S = 60

#: The two bars a candidate must clear.  Both, not either -- see resolve.py.
DEFAULT_ACCEPT_SCORE = 0.72
DEFAULT_ACCEPT_MARGIN = 0.10


class ConfigError(Exception):
    """A root that cannot be added, with a sentence fit to show a user."""


@dataclass
class Root:
    root_id: str
    root_path: str
    root_label: str = ""
    #: Folders under this root that Scan does not walk -- **relative** paths,
    #: forward slashes, no leading or trailing slash: the spelling of
    #: ``local_file.rel_path``, so a file's row and an exclusion compare
    #: without a conversion.  Relative rather than absolute for
    #: ``repoint_root``'s reason: a drive letter that changes must carry the
    #: exclusions with it, and an absolute list would point at the old drive.
    #: An excluded folder covers everything beneath it (``is_excluded``).
    excluded_subfolders: list[str] = field(default_factory=list)

    def resolved(self) -> Path:
        return Path(self.root_path).expanduser()

    def is_excluded(self, rel_dir: str) -> bool:
        """True when ``rel_dir`` is an excluded folder or sits under one.

        ``os.path.normcase`` on both sides: on Windows the walk reports the
        case the disk has and the user ticked the case the listing showed,
        and those are the same folder whatever their spelling.
        """
        rel = os.path.normcase(normalise_rel(rel_dir))
        if not rel:
            return False
        for ex in self.excluded_subfolders:
            e = os.path.normcase(ex)
            if rel == e or rel.startswith(e + "/"):
                return True
        return False


def normalise_rel(rel: str) -> str:
    """One spelling for a folder under a root: forward slashes, no ends."""
    return str(rel).replace("\\", "/").strip("/")


@dataclass
class Config:
    version: int = CONFIG_VERSION
    next_root_number: int = 1
    roots: list[Root] = field(default_factory=list)

    probe_jobs: int = DEFAULT_PROBE_JOBS
    probe_timeout_s: int = DEFAULT_PROBE_TIMEOUT_S
    ffprobe_path: str | None = None

    accept_score: float = DEFAULT_ACCEPT_SCORE
    accept_margin: float = DEFAULT_ACCEPT_MARGIN

    #: Set only by ``load()``, never serialised (``to_json`` is an explicit
    #: dict, not ``asdict``, so these two cannot leak into the file).
    #:
    #: **A damaged config is not an empty one, and the difference is the whole
    #: root folder list.**  ``load()``'s docstring has always promised that a
    #: corrupt file is left on disk "rather than a file we overwrote on their
    #: behalf" — but it returned a bare ``Config()``, which is byte-identical
    #: to a first run, and the next ``add_root`` called ``save()`` and wrote
    #: that emptiness over the only record of which folders the user chose.
    #: This is ``UserProfile._damaged``'s rule, which was already right about
    #: the same class of file: *refuse every write, do not merely fail to save*.
    damaged: bool = False
    damage_reason: str = ""

    # ---------------------------------------------------------------- roots
    def root_by_id(self, root_id: str) -> Root | None:
        for r in self.roots:
            if r.root_id == root_id:
                return r
        return None

    def add_root(self, path: str | os.PathLike, label: str = "",
                 root_id: str | None = None) -> Root:
        """Append a root, refusing anything that would make a file ambiguous.

        ``root_id`` revives a retired id (2026-09-25): Manage Data passes the
        id ``local_data.db`` last knew this folder by, so the rows, probes,
        matches and pins under it are found again rather than rebuilt.  An
        id already in use, or ``None``, falls back to a fresh one -- the
        config never trusts the caller to keep ids unique.

        **Nesting is rejected here rather than de-duplicated during the walk.**
        A file reachable from two roots has two valid ``(root_id, rel_path)``
        keys, and no amount of walk-time de-duplication can decide afterwards
        which one its probe row and its match belong to.  Catching it at the
        moment the user picks the folder is the only point where the answer is
        obvious and the message can be useful.
        """
        p = Path(path).expanduser()
        try:
            p = p.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ConfigError(f"{path} cannot be read ({exc})") from exc
        if not p.is_dir():
            raise ConfigError(f"{p} is not a folder")

        for existing in self.roots:
            e = existing.resolved()
            try:
                e = e.resolve()
            except (OSError, RuntimeError):
                continue
            if p == e:
                raise ConfigError(f"{p} is already a root")
            if _is_within(p, e):
                raise ConfigError(
                    f"{p} is already covered by the root {e}. Remove that one "
                    f"first, or add a different folder."
                )
            if _is_within(e, p):
                raise ConfigError(
                    f"{p} contains the existing root {e}. Remove that one "
                    f"first, or add a different folder."
                )

        used = {r.root_id for r in self.roots}
        if root_id and root_id not in used:
            rid = str(root_id)
        else:
            while f"r{self.next_root_number}" in used:
                self.next_root_number += 1
            rid = f"r{self.next_root_number}"
            self.next_root_number += 1
        root = Root(root_id=rid, root_path=str(p), root_label=label or p.name)
        self.roots.append(root)
        return root

    def set_excluded(self, root_id: str, rel_dir: str, on: bool) -> Root:
        """Exclude one folder under a root, or include it again.

        The list is kept as the user ticked it -- a folder excluded on its
        own and then covered by an excluded parent stays in the list, so that
        unticking the parent restores exactly the state before it was ticked
        rather than silently including the child too.
        """
        root = self.root_by_id(root_id)
        if root is None:
            raise ConfigError(f"no root {root_id}")
        rel = normalise_rel(rel_dir)
        if not rel:
            raise ConfigError("a root cannot exclude itself — Remove it instead")
        key = os.path.normcase(rel)
        kept = [e for e in root.excluded_subfolders
                if os.path.normcase(e) != key]
        if on:
            kept.append(rel)
        root.excluded_subfolders = sorted(kept, key=os.path.normcase)
        return root

    def remove_root(self, root_id: str) -> bool:
        before = len(self.roots)
        self.roots = [r for r in self.roots if r.root_id != root_id]
        return len(self.roots) != before

    def repoint_root(self, root_id: str, new_path: str | os.PathLike) -> Root:
        """Change where a root points, **keeping its id**.

        This is the repair path for a drive letter that changed.  Set
        Directories needs it as a third action alongside add and remove; adding
        the new location and removing the old one is NOT equivalent, because
        the new root gets a new id and every file underneath is re-probed and
        re-matched from scratch.
        """
        root = self.root_by_id(root_id)
        if root is None:
            raise ConfigError(f"no root {root_id}")
        p = Path(new_path).expanduser()
        try:
            p = p.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ConfigError(f"{new_path} cannot be read ({exc})") from exc
        if not p.is_dir():
            raise ConfigError(f"{p} is not a folder")
        root.root_path = str(p)
        if not root.root_label:
            root.root_label = p.name
        return root

    # ----------------------------------------------------------- json shape
    def to_json(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "next_root_number": self.next_root_number,
            "roots": [asdict(r) for r in self.roots],
            "probe": {
                "jobs": self.probe_jobs,
                "timeout_s": self.probe_timeout_s,
                "ffprobe": self.ffprobe_path,
            },
            "match": {
                "accept_score": self.accept_score,
                "accept_margin": self.accept_margin,
            },
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Config":
        cfg = cls()
        cfg.version = int(data.get("version", CONFIG_VERSION))
        cfg.next_root_number = int(data.get("next_root_number", 1))

        # **A wrong-shaped ``roots`` is damage, not an empty list.**  Iterating
        # a JSON *object* here yields its keys — strings — every one of which
        # failed the ``isinstance(raw, dict)`` test below and was skipped, so a
        # hand edit that turned the list into an id-keyed map silently produced
        # a config with no roots at all: byte-identical to a first run, and the
        # user's next Add wrote it back over the only copy.  ``UserProfile``
        # already refuses the same edit on ``accounts``; this is its twin.
        raw_roots = data.get("roots", [])
        if raw_roots is None:
            raw_roots = []
        if not isinstance(raw_roots, list):
            raise ValueError("'roots' is a %s, not a list"
                             % type(raw_roots).__name__)
        for raw in raw_roots:
            if not isinstance(raw, dict) or not raw.get("root_path"):
                # Silently dropping ONE root is the same loss as dropping all
                # of them, only harder to notice.
                raise ValueError("a root folder entry has no root_path")
            # A missing list is an old file and means nothing excluded; a
            # list that is not a list is the same hand-edit damage as
            # ``roots`` above, and dropping it would silently walk folders
            # the user shut out.
            raw_ex = raw.get("excluded_subfolders")
            if raw_ex is None:
                raw_ex = []
            if not isinstance(raw_ex, list):
                raise ValueError("excluded_subfolders is a %s, not a list"
                                 % type(raw_ex).__name__)
            excluded = sorted({normalise_rel(e) for e in raw_ex
                               if normalise_rel(e)}, key=os.path.normcase)
            cfg.roots.append(Root(
                root_id=str(raw.get("root_id") or f"r{cfg.next_root_number}"),
                root_path=str(raw["root_path"]),
                root_label=str(raw.get("root_label") or ""),
                excluded_subfolders=excluded,
            ))

        # A hand-edited file that added a root without bumping the counter must
        # not hand out an id that is already in use.
        used = {r.root_id for r in cfg.roots}
        while f"r{cfg.next_root_number}" in used:
            cfg.next_root_number += 1

        probe = data.get("probe") or {}
        cfg.probe_jobs = max(1, int(probe.get("jobs", DEFAULT_PROBE_JOBS)))
        cfg.probe_timeout_s = max(5, int(probe.get("timeout_s", DEFAULT_PROBE_TIMEOUT_S)))
        ff = probe.get("ffprobe")
        cfg.ffprobe_path = str(ff) if ff else None

        match = data.get("match") or {}
        cfg.accept_score = float(match.get("accept_score", DEFAULT_ACCEPT_SCORE))
        cfg.accept_margin = float(match.get("accept_margin", DEFAULT_ACCEPT_MARGIN))
        return cfg


def _is_within(child: Path, parent: Path) -> bool:
    """True when ``child`` sits under ``parent``.

    ``Path.is_relative_to`` needs 3.9 and does the right thing with case on
    Windows only because both sides have been ``resolve()``d first.
    """
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def load(path: Path) -> Config:
    """Read the config, tolerating absence and damage.

    A missing file is a first run.  A corrupt one is *not* silently replaced --
    it is left on disk and a config marked ``damaged`` is returned, so a user
    who hand-edited it into invalidity still has their folder list to fix
    rather than a file we overwrote on their behalf.

    **That last sentence was a promise the code did not keep until
    2026-08-25.**  A damaged read returned a bare ``Config()`` -- identical in
    every way to a first run -- and the next ``add_root`` wrote it back over
    the real file through ``save()``.  ``damaged`` is what makes the two
    distinguishable, and ``save()`` refuses one.

    ``from_json`` is inside the ``try`` for the same reason: it calls ``int()``
    and ``float()`` on fields a human can edit, so ``"jobs": "six"`` used to
    raise ``ValueError`` straight out of this function -- and its caller is a
    Qt slot, where the traceback is swallowed and Manage Data simply never
    opens again.
    """
    try:
        raw = json.loads(path.read_text("utf-8"))
        if not isinstance(raw, dict):
            return Config(damaged=True, damage_reason=(
                "config.json does not contain a JSON object."))
        return Config.from_json(raw)
    except FileNotFoundError:
        return Config()
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return Config(damaged=True, damage_reason=(
            "config.json could not be read (%s)." % exc))


def save(cfg: Config, path: Path) -> None:
    """Write atomically: temp file in the same folder, then ``os.replace``.

    Same folder matters -- ``os.replace`` is only atomic within a filesystem,
    and a temp directory can easily be on another volume.

    **A damaged config refuses to be written.**  The whole point of marking it
    is that the file on disk is the only copy of the root list; writing an
    in-memory stand-in over it is the one outcome that cannot be undone.
    """
    if cfg.damaged:
        raise ConfigError(
            "%s Root folders cannot be changed until it is fixed or removed — "
            "the file on disk is the only record of which folders you chose."
            % (cfg.damage_reason or "config.json could not be read."))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(cfg.to_json(), fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
