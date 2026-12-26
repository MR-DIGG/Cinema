"""Which files are the same episode in another version -- cropped or not.

A quality ladder cannot tell a cropped 1080p episode from an uncropped 1080p
one, and a household's file names only sometimes say.  Two facts can, and this
module is the one place they are weighed (LAYOUT.md 9.7d):

1. **The name, when it says.**  ``[Uncropped 480p]`` is the household's own
   word and is believed.
2. **The shape, when the name does not** -- and only ever by COMPARISON with
   another file of the same episode.  1920x1080 beside 1440x1080 is a crop;
   1440x1080 alone is just an old show.
3. **Nothing, when the shapes agree.**  An unlabelled file stays unlabelled
   rather than guessed at.

Pure functions over plain mappings: no database, no Qt.  ``library`` feeds it
rows, Match counts episodes with it, and Tidy Names asks it whether two copies
are the same picture.
"""

from __future__ import annotations

import collections
import re

CROPPED = "cropped"
UNCROPPED = "uncropped"
OPPOSITE = {CROPPED: UNCROPPED, UNCROPPED: CROPPED}

#: How much wider one picture must be than another before it is a different
#: shape.  16:9 over 4:3 is 1.33; encodes of one picture differ by a few lines
#: of trimming, which is well under this.
SHAPE_RATIO = 1.15
#: How far two files' lengths may differ and still be one episode.  One
#: Piece's cropped files run 10 to 24 seconds longer than its uncropped ones,
#: under 2 %.  A half-length file beside a whole one is not a version of it.
LENGTH_SLACK = 0.10

_WORD_RE = re.compile(r"\b(un[\s._-]?cropped|cropped)\b", re.I)
_BRACKET_RE = re.compile(r"[\[\(]([^\]\)]*)[\]\)]")
_RESOLUTION_RANK = {"4k": 0, "1080p": 1, "720p": 2, "sd": 3}
#: Cropped leads because it is what a show opened on before it had a choice.
_CROP_RANK = {CROPPED: 0, "": 1, UNCROPPED: 2}


def crop_from_name(rel_path) -> str:
    """``cropped`` | ``uncropped`` | ``""`` -- what the household wrote.

    Read from the file name's brackets, then from the folder names, deepest
    first (``Episode 001-206 Uncropped (480p)``).  Not from the file name's
    bare words: an episode may be *called* "Cropped Out".
    """
    parts = [p for p in str(rel_path or "").replace("\\", "/").split("/") if p]
    if not parts:
        return ""
    for text in [" ".join(_BRACKET_RE.findall(parts[-1]))] + parts[-2::-1]:
        found = _WORD_RE.search(text)
        if found:
            return CROPPED if found.group(1).lower() == CROPPED else UNCROPPED
    return ""


def shape(row) -> float:
    """Width over height, or 0.0 when Probe has not said."""
    width, height = row["width"] or 0, row["height"] or 0
    return float(width) / float(height) if width and height else 0.0


def shapes_differ(a, b) -> bool:
    a, b = shape(a), shape(b)
    return bool(a and b) and max(a, b) / min(a, b) >= SHAPE_RATIO


def crop_labels(rows) -> dict:
    """``{file_id: "cropped" | "uncropped" | ""}`` for one episode's files."""
    out = {int(r["file_id"]): crop_from_name(r["rel_path"]) for r in rows}
    said = [r for r in rows if out[int(r["file_id"])]]
    for row in rows:
        file_id = int(row["file_id"])
        if out[file_id]:
            continue
        others = [r for r in rows if shapes_differ(row, r)]
        if not others:
            continue                          # one shape: nothing to compare
        named = [r for r in said if r in others]
        same = [r for r in said if r not in others and shape(r)]
        if same:
            out[file_id] = crop_from_name(same[0]["rel_path"])
        elif named:
            out[file_id] = OPPOSITE[crop_from_name(named[0]["rel_path"])]
        else:
            widest = max(others, key=shape)
            out[file_id] = (UNCROPPED if shape(widest) > shape(row)
                            else CROPPED)
    return out


def same_picture(a, b) -> bool:
    """Could one of these files stand in for the other?

    False for a cropped copy beside an uncropped one, by name or by shape.
    Tidy Names' question: a different picture is never a spare.
    """
    labels = crop_labels([a, b])
    return (labels[int(a["file_id"])] == labels[int(b["file_id"])]
            and not shapes_differ(a, b))


def difference(primary, row) -> str:
    """What sets ``row`` apart from ``primary`` as a picture, in the words a
    name would use -- ``Uncropped 480p`` -- or ``""`` when nothing does, or
    when the two are not one length and so may not be one episode."""
    if not _one_length([primary, row]):
        return ""
    crops = crop_labels([primary, row])
    here, there = crops[int(row["file_id"])], crops[int(primary["file_id"])]
    if here == there and row["resolution_class"] == primary["resolution_class"]:
        return ""
    number = row["resolution_class"] or ""
    if number == "sd" and row["height"]:
        number = "%dp" % int(row["height"])
    return " ".join(x for x in (here.capitalize(), number) if x)


def _one_length(rows) -> bool:
    lengths = [float(r["duration_s"] or 0) for r in rows]
    return min(lengths) > 0 and max(lengths) <= min(lengths) * (1 + LENGTH_SLACK)


def episode_versions(rows, swapped: bool = False) -> list:
    """The episodes held in more than one version.

    ``rows`` are one title's episode files.  Returns a list of
    ``{version_key: file_id}``, one per such episode, where a key is
    ``(crop, resolution_class, hdr_format)``.  Files that share an episode but
    cannot be told apart -- a second download, or the two halves of ``E04a``
    and ``E04b`` -- are not versions, and their episode is left out.

    ``swapped`` is the household saying the labels are the wrong way round.
    """
    groups = collections.defaultdict(list)
    for row in rows:
        if row["season_number"] is None or row["episode_number"] is None \
                or not row["resolution_class"]:
            continue
        groups[(row["season_number"], row["episode_number"],
                row["part_number"])].append(row)
    out = []
    for group in groups.values():
        if len(group) < 2 or not _one_length(group):
            continue
        labels = crop_labels(group)
        keyed = {}
        for row in group:
            crop = labels[int(row["file_id"])]
            if swapped:
                crop = OPPOSITE.get(crop, crop)
            keyed[(crop, row["resolution_class"],
                   row["hdr_format"] or "")] = int(row["file_id"])
        if len(keyed) == len(group):
            out.append(keyed)
    return out


def rank(key) -> tuple:
    """Default first: cropped, then the best resolution, then HDR."""
    crop, resolution, hdr = key
    return (_CROP_RANK.get(crop, 9), _RESOLUTION_RANK.get(resolution, 9),
            0 if hdr else 1, hdr)


def nearest(keyed: dict, wanted) -> int:
    """This episode's file for ``wanted``, or the closest it has: the same
    crop before the same resolution, then the default."""
    if wanted in keyed:
        return keyed[wanted]
    best = min(keyed, key=lambda k: (k[0] != wanted[0], k[1] != wanted[1],
                                     rank(k)))
    return keyed[best]


def label(key, height: int = 0) -> str:
    """``1080p Cropped`` -- the number is the real one, so a 640x480 file
    says ``480p`` where the ladder's own word is ``sd``."""
    crop, resolution, hdr = key
    number = {"4k": "4K"}.get(resolution, resolution)
    if resolution == "sd" and height:
        number = "%dp" % int(height)
    return " ".join(x for x in (number, hdr, crop.capitalize()) if x)


def key_text(key) -> str:
    """A key as the profile stores it."""
    return "|".join(key)
