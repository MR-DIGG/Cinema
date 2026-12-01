"""A matched title -> the filename it should have.  ``LAYOUT.md`` §23.

**The inverse of `parse.py`, and it lives beside it for that reason.**  That
module reads a name and guesses a title; this one takes a title the library has
already agreed and writes the name back.  They have to agree about the house
format -- ``Title · Year.ext`` -- and two modules in different packages
agreeing about a format by coincidence is how the format drifts.

Everything here is a pure function of a title, a year and an extension.  No
database, no disk, no Qt: `tidy_names.py` does the reading and the renaming,
and `selftest.py` can hold this half down without either.

**Windows refuses nine characters in a filename** -- ``\\ / : * ? " < > |`` --
and IMDb titles use four of them.  Each gets one fixed replacement, so the same
title always produces the same name; a rule that depended on context would make
two files of one film disagree.  Measured against the live library (4,278
matched film files, 2026-08-26): 634 titles carry a colon, 9 a slash, 7 a
question mark, 4 an asterisk, and none of the rest.
"""

from __future__ import annotations

import difflib
import re
import unicodedata

#: The house format's separator, and the reason `·` is not simply substituted:
#: it is a legal filename character, so a title carrying one is only a problem
#: when it could be mistaken for this.
SEPARATOR = " · "

#: One replacement each, and the two that are not a single character are the
#: two that were measured rather than guessed.
SUBSTITUTIONS = {
    ":": " - ",     # 634 titles.  "Godzilla: King of the Monsters!"
    "/": "-",       # 9.  "50/50", "Face/Off", "V/H/S/Beyond"
    "\\": "-",
    "|": "-",
    "?": "",        # 7.  "Who's Afraid of Virginia Woolf?"
    '"': "'",
    "<": "",
    ">": "",
}

#: Windows will not take a file named for one of these, with or without an
#: extension.  No film is called CON, but a title reduced to one by the
#: substitutions above could be, and the failure mode is a rename that throws
#: on one file in the middle of a batch.
_RESERVED = frozenset("""
con prn aux nul
com1 com2 com3 com4 com5 com6 com7 com8 com9
lpt1 lpt2 lpt3 lpt4 lpt5 lpt6 lpt7 lpt8 lpt9
""".split())


def sanitise_title(title: str) -> str:
    """A title, safe to put in a filename, with as little lost as possible.

    **The asterisk rule is split in two and that was measured.**  Every one of
    the four asterisks in the library is a censor: dropping them all turns
    *Totally F\\*\\*\\*ed Up* into *Totally Fed Up*, which reads as a different
    film, while turning them all into dashes leaves *Thunderbolts\\** with a
    dangling one.  Inside a word it becomes a dash and keeps the joke; at a
    word's end it goes.

    **Trailing dots are KEPT, and that is deliberate.**  Windows silently eats
    a dot at the end of a *filename*, but a title is never at the end here --
    `` · 1924.mp4`` always follows -- so Windows never sees it.  Stripping
    would quietly rename *Sherlock Jr.*, *Super Mario Bros.*, *Monsters, Inc.*,
    *Emma.* and seventeen more titles in the live library.  Trailing *spaces*
    still go, because those Windows does eat.
    """
    text = str(title or "")
    text = re.sub(r"\*+(?=\s|$)", "", text)          # a censor star at the end
    text = text.replace("*", "-")                    # one inside a word
    for bad, good in SUBSTITUTIONS.items():
        text = text.replace(bad, good)
    # The house separator, only where it could be read AS the separator.  A
    # title with a bare one keeps it: `WALL·E` has no spaces around its dot, so
    # `parse` still reads `WALL·E · 2008.mp4` correctly.
    text = text.replace(SEPARATOR, " - ")
    text = re.sub(r"[\x00-\x1f]", "", text)          # control characters
    text = re.sub(r"\s+", " ", text).strip()
    if text.split(".")[0].lower() in _RESERVED:
        text += "_"
    return text


def target_filename(title: str, year, extension: str) -> str:
    """``"Title · Year.ext"`` — the house format, in one place.

    A title with no year keeps the separator off rather than printing an empty
    one: `parse` reads a trailing ``· `` with nothing after it as part of the
    title, so a name built that way would not survive its own round trip.
    """
    safe = sanitise_title(title)
    ext = str(extension or "")
    if not safe:
        return ""
    if year in (None, "", 0):
        return safe + ext
    return f"{safe}{SEPARATOR}{year}{ext}"


# ------------------------------------------------------- describing a change

#: What kind of difference this is, worst first.  The order is the order Window
#: 9 lists them in, and it is the INVERSION of Unresolved's: there the big
#: group is the interesting one, here the big group is the safe one and the
#: two-row class at the top is where a wrong match hides.
CHANGE_ORDER = (
    "a surplus copy",
    "two copies, one name",
    "a different title",
    "a word or two",
    "accents and punctuation",
    "accents",
    "punctuation only",
)

#: How alike two names have to be, by word, to be "a word or two" rather than
#: a different title.  0.6 keeps *Highlander IV Endgame* → *Highlander -
#: Endgame* out of the alarming class and leaves *Mulholland Dr · 1999* →
#: *Mulholland Drive · 2001* in it.
WORD_OVERLAP = 0.6


def _letters(text: str) -> str:
    """Letters and digits, lowercased, **accents kept**.

    Keeping them is the whole point: a comparison that dropped `é` could not
    tell an accent being restored from a letter being deleted, and the first
    version of `classify_change` did exactly that — it put *Leon The
    Professional* → *Léon - The Professional* in "accents" and lost the fact
    that a dash had been added too.
    """
    return "".join(c for c in text.lower() if c.isalnum())


def _marks(text: str) -> str:
    """Everything that is not a letter or a digit — spaces included, because
    a colon becoming ``" - "`` is three characters of punctuation and one of
    them is a space."""
    return "".join(c for c in text if not c.isalnum())


def _deaccent(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text)
                   if not unicodedata.combining(c))


def classify_change(current: str, target: str) -> str:
    """Which of `CHANGE_ORDER` this rename is — never either ``two copies``.

    Those two are properties of a *pair* of files rather than of one name, so
    only `tidy_names.py` can decide them; everything here is decidable from
    two strings.
    """
    here_letters, there_letters = _letters(current), _letters(target)
    if here_letters == there_letters:
        # Same letters, same accents: whatever moved was punctuation.
        return "punctuation only"
    if _deaccent(here_letters) == _deaccent(there_letters):
        # Same letters once the accents are taken off, so the accents are what
        # changed — and the punctuation may have changed with them.
        return ("accents and punctuation"
                if _marks(current) != _marks(target) else "accents")
    here = set(re.findall(r"[a-z0-9]+", current.lower()))
    there = set(re.findall(r"[a-z0-9]+", target.lower()))
    if here and there and len(here & there) / len(here | there) >= WORD_OVERLAP:
        return "a word or two"
    return "a different title"


def diff_segments(current: str, target: str) -> list:
    """``[(text, changed), …]`` over the TARGET — what the row draws.

    A person comparing two long filenames character by character will miss a
    single comma, so the after-line is drawn with its changed runs marked and
    the before-line is left plain.  Built from `difflib` opcodes rather than a
    word diff: the changes this window makes are usually one character.
    """
    out = []
    for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(
            None, str(current or ""), str(target or "")).get_opcodes():
        if tag == "equal":
            out.append((target[j1:j2], False))
        elif tag in ("replace", "insert"):
            out.append((target[j1:j2], True))
    return [seg for seg in out if seg[0]]


# ======================================================== television — §23b
#
# The same house format, one field longer.  A film is `Title · Year.ext`; an
# episode is `Show · Year - SnnEnn - Episode Title.ext`, a season folder is
# `Show · Year - Season nn[ - Arc]`, and the series folder is the film shape
# with no extension.  Everything a title goes through -- the colon rule, the
# split asterisk rule, trailing dots kept -- it goes through here too, via
# `sanitise_title`, so films and television cannot drift apart.

#: The season/episode code as this program writes it.  Two digits, widened
#: when a number needs more: `E1158` exists in this library.  A double
#: episode writes both numbers (`S06E01E02`) -- the shape most of the
#: household's own doubles already had -- and a segment keeps its letter
#: (`S03E04a`), because two eleven-minute halves of one numbered episode are
#: two files that the library has one title for.
def episode_code(season, episode, episode_end=None, segment: str = "") -> str:
    code = "S%02dE%02d" % (int(season or 0), int(episode or 0))
    if episode_end is not None and int(episode_end) != int(episode or 0):
        code += "E%02d" % int(episode_end)
    if segment:
        code += str(segment).lower()
    return code


#: What a current episode filename looks like, cut into the three fields the
#: classifier compares -- the series prefix, the code, the episode title.
#: The double-episode forms (`S02E03E04`, `S02 E14-E15`, `E01-02`) are read
#: with BOTH numbers, so `tidy_names.py` can weigh the file against the
#: catalogue and say whether it really holds two episodes (§23b.2).
_CODE_RE = re.compile(
    r"(?<![a-zA-Z0-9])[sS](\d{1,2})[\s._-]*[eE](\d{1,4})"
    r"(?P<double>[\s._]*-?[\s._]*[eE](?P<end>\d{1,4})|-(?P<end2>\d{1,4}))?"
    r"(?P<segment>[a-dA-D])?(?![a-zA-Z0-9])")
_NX_RE = re.compile(r"(?<![a-zA-Z0-9])(\d{1,2})[xX](\d{1,4})(?![a-zA-Z0-9])")
#: `Yakitate!! Japan.E01-[NAFT]`: an episode with no season word at all.
_E_ONLY_RE = re.compile(r"(?<![a-zA-Z0-9])[eE](\d{1,4})(?![a-zA-Z0-9])")
_DASH_NUMBER_RE = re.compile(r"[\s._-]-[\s._-](\d{1,4})(?![\dpP])")
#: `01. The Evil Spirit (2000)`: an ordinal in front and nothing else.  A name
#: shaped like this has no series prefix at all, and everything after the
#: number is the title the household typed -- which is exactly what the first
#: version of this reader threw away for thirteen JoJo OVA episodes.
_ORDINAL_RE = re.compile(r"^\s*(\d{1,3})[.)]\s+(?=\S)")
#: A trailing `(1)` / `(2)` is a PART of the episode, not a copy of it: the
#: household's Ulysses 31 halves are nine and fourteen minutes long.
_PART_RE = re.compile(r"[\s._-]*\((\d)\)\s*$")


def split_episode_name(stem: str) -> dict:
    """``{"prefix", "code", "double", "tail", "season", "episode",
    "episode_end", "segment", "part"}`` of a stem.

    ``prefix`` is what stands before the code with its trailing separators
    cut; ``tail`` is what follows the code with its leading separators cut --
    the episode title the household typed, which the renamer may never
    throw away.  ``double`` is true for the two-episode forms and
    ``episode_end`` carries the second number.  A stem with no code at all
    comes back with ``code == ""`` and the whole stem in ``prefix``.
    """
    text = str(stem or "")
    part = None
    pm = _PART_RE.search(text)
    if pm:
        part = int(pm.group(1))
        text = text[:pm.start()]
    m = _CODE_RE.search(text)
    kind = "se"
    if m is None:
        m = _NX_RE.search(text)
        kind = "nx"
    if m is None:
        m = _E_ONLY_RE.search(text)
        kind = "e"
    if m is None:
        m = _DASH_NUMBER_RE.search(text)
        kind = "dash"
    if m is None:
        m = _ORDINAL_RE.match(text)
        kind = "ordinal"
    if m is None:
        return {"prefix": text.strip(" ._-"), "code": "", "double": False,
                "tail": "", "season": None, "episode": None,
                "episode_end": None, "segment": "", "part": part}
    if kind in ("dash", "e", "ordinal"):
        season, episode = None, int(m.group(1))
    else:
        season, episode = int(m.group(1)), int(m.group(2))
    episode_end = None
    segment = ""
    if kind == "se":
        if m.group("double"):
            end = m.group("end") or m.group("end2")
            episode_end = int(end) if end else None
        segment = (m.group("segment") or "").lower()
    return {"prefix": text[:m.start()].strip(" ._-"),
            "code": text[m.start():m.end()].strip(" ._-"),
            "double": episode_end is not None,
            "tail": _clean_tail(text[m.end():]),
            "season": season, "episode": episode,
            "episode_end": episode_end, "segment": segment, "part": part}


_BRACKET_GROUP_RE = re.compile(r"[\[\(][^\]\)]*[\]\)]")
_HEX_HASH_RE = re.compile(r"^[0-9A-Fa-f]{8}$")


def _clean_tail(text: str) -> str:
    """The episode title a name carries, with release tags cut off it.

    `Yakitate!! Japan.E01-[NAFT]` carries no title; `[NAFT]` is the group.
    A bracketed run that is a release token, a resolution or a CRC hash is
    not part of a title and is not kept by the never-lose rule -- it is
    exactly what IMDb CAN regenerate, namely nothing.
    """
    def keep(m):
        inner = m.group(0)[1:-1].strip()
        # A single token in brackets is a tag -- `[NAFT]`, `[drgn]`, `(1)` --
        # never a title; a title in brackets has a space in it.
        if (not inner or " " not in inner or _RELEASE_JUNK_RE.search(inner)
                or _HEX_HASH_RE.match(inner)):
            return ""
        return m.group(0)
    text = _BRACKET_GROUP_RE.sub(keep, str(text or ""))
    return re.sub(r"\s+", " ", text).strip(" ._-")


def _letters_prefix_cut(text: str, head: str) -> str:
    """``text`` with ``head`` cut off the front, compared letter by letter so
    punctuation and case do not count: `Sailor Moon S` less `Sailor Moon`
    is `S`, `s3-) Sailor Moon S` less `Sailor Moon` is `S` too."""
    want = _letters(head)
    if not want:
        return text
    have = _letters(text)
    if not have.startswith(want):
        return text
    seen = 0
    for i, ch in enumerate(text):
        if ch.isalnum():
            seen += 1
            if seen == len(want):
                rest = text[i + 1:]
                # `Haikyuu!! To The Top` less `Haikyuu!!`: the marks that
                # belonged to the title's last word go with it.
                return re.sub(r"^[^\w\(\[]+", "", rest)
    return ""


def fallback_tail(stem: str, show_title: str) -> str:
    """What a name with no readable code says beyond the series' own words.

    `[Anime Time] One Piece Movie 03 (2002) - Chopper's Kingdom in the
    Strange Animal Island` has no `SnnEnn`, so `split_episode_name` files the
    whole stem as the prefix and offers no tail.  The never-lose rule needs
    one: the release group goes, the series' words go, the year in brackets
    goes, and what is left is what the household typed.
    """
    text = _LEADING_GROUP_RE.sub("", str(stem or ""))
    text = text.strip(" ._-")
    cut = _letters_prefix_cut(text, show_title)
    if cut != text:
        text = cut
    text = _clean_tail(text)
    if _letters(text) == _letters(show_title):
        return ""
    return text


#: IMDb writes the two halves of a two-part story `The End: Part 1` and `The
#: End: Part 2`; a file that holds both is named for the story once.
_PART_TAIL_RE = re.compile(
    r"[\s:,\-–]*\(?\bpart\s+(?:\d{1,2}|one|two|three|four|i{1,3}|iv)\)?\s*$",
    re.I)


def double_title(first_title: str, second_title: str) -> str:
    """The title a double episode's file carries.

    The shared story once (`And the Two Openings`) when the two are one
    story in two parts; joined with an ampersand (`Brown Shag Carpet & White
    Orchids`) when they are two stories aired as one.
    """
    a = _PART_TAIL_RE.sub("", str(first_title or "")).strip()
    b = _PART_TAIL_RE.sub("", str(second_title or "")).strip()
    if a and b and _letters(a) == _letters(b):
        return a
    if a and b:
        return f"{a} & {b}"
    return a or b


def title_key(text: str, keep_part: bool = False) -> tuple:
    """A title reduced to the set of stories it names, for matching a file's
    tail against the catalogue.  `Prow Beaten/Baga's Rival` and `Prow Beaten
    and Baga's Rival` are the same two stories; `The Crab with the Golden
    Claws: Part 1` names the same story as `The Crab with the Golden Claws`
    -- unless ``keep_part``, when the part number tells them apart."""
    text = _deaccent(str(text or "")).lower()
    if not keep_part:
        text = _PART_TAIL_RE.sub("", text)
    parts = re.split(r"\s*(?:/|&|\band\b|:|\+)\s*", text)
    keys = tuple(sorted(_letters(p) for p in parts if _letters(p)))
    return keys


def episode_filename(show_title: str, year, season, episode,
                     episode_title: str, extension: str,
                     episode_end=None, segment: str = "", part=None,
                     variant: str = "") -> str:
    """``Show · Year - SnnEnn - Episode Title.ext``.

    An empty ``episode_title`` leaves the last field off rather than printing
    a dangling dash: the household's own files without one look exactly
    like that, and `split_episode_name` reads them back with an empty tail.
    A ``part`` is written `- Part 1` after the title; a ``variant`` -- the
    words that tell a second copy of an episode from the first -- goes last,
    in square brackets, where `_clean_tail` reads it back as a tag.
    """
    head = target_filename(show_title, year, "")
    if not head:
        return ""
    name = f"{head} - {episode_code(season, episode, episode_end, segment)}"
    title = sanitise_title(episode_title) if episode_title else ""
    if title:
        name += f" - {title}"
    if part is not None:
        name += " - Part %d" % int(part)
    variant = sanitise_title(variant).strip("[] ") if variant else ""
    if variant:
        name += f" [{variant}]"
    return name + str(extension or "")


def series_folder_name(show_title: str, year) -> str:
    return target_filename(show_title, year, "")


def season_folder_name(show_title: str, year, season, arc: str = "") -> str:
    """``Show · Year - Season nn[ - Arc]``.

    **The arc is kept as a suffix and that is a rule, not taste.**  IMDb has no
    arc names, so nothing could regenerate `Season 20 - Wano Country` once it
    was gone; the same rule that keeps a typed episode title.  `parse.py`'s
    season regex reads both shapes to the same number, so the suffix costs
    matching nothing.
    """
    head = target_filename(show_title, year, "")
    if not head:
        return ""
    name = f"{head} - Season %02d" % int(season or 0)
    arc = sanitise_title(arc) if arc else ""
    if arc:
        name += f" - {arc}"
    return name


#: What a folder name says beyond its season number: the arc.  The season
#: word and number go, so does a house-format `Show · Year -` prefix in front,
#: so does a bare year in brackets after (`Season 2 (1986)` is not an arc
#: called `(1986)`), and so does a release group's bracket.
_SEASON_WORD_RE = re.compile(
    r"(?:^|[\s._-])(?:season|series|s)[\s._-]*\d{1,2}(?![\d])", re.I)
_BRACKET_YEAR_RE = re.compile(
    r"^[\s._-]*[\(\[]\s*(?:19|20)\d\d(?:\s*-\s*(?:19|20)?\d\d)?\s*[\)\]]")
_ANY_YEAR_RE = re.compile(
    r"(?:\s*·\s*|[\s._-]*[\(\[]\s*)(?:19|20)\d\d(?:\s*-\s*(?:19|20)?\d\d)?\s*[\)\]]?")
_LEADING_GROUP_RE = re.compile(r"^\[[^\]]*\]\s*")
#: `Season 03 - The Johto Journeys Episodes`: the last word says nothing.
_EPISODES_WORD_RE = re.compile(r"[\s._-]*\b(?:episodes?|eps)\b\s*$", re.I)
#: A release folder's tail is not an arc.  `The.Adventures.of.Tintin.S03.1080p.
#: BluRay.REMUX.AVC.FLAC.2.0-PrivateHD` says nothing IMDb could not say again.
_RELEASE_JUNK_RE = re.compile(
    r"\b(?:\d{3,4}[pi]|bluray|blu-ray|remux|web-?dl|webrip|hdtv|dvd|bd|"
    r"x26[45]|h\.?26[45]|hevc|avc|aac|ac3|eac3|flac|dts|dual[\s._-]*audio|"
    r"10bit|8bit|4k|uhd|upscale|uncropped|cropped|eng(?:lish)?[\s._-]*dub|dub|sub(?:bed)?)\b", re.I)
_ROMAN_OR_NUMBER_RE = re.compile(r"^(?:[ivx]{1,5}|\d{1,3})$", re.I)
_BARE_YEAR_RE = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")


def arc_of_folder(folder_name: str, show_title: str = "") -> str:
    """The arc a folder is named for, or ``""``.

    With a ``show_title`` the series' own words are cut wherever they stand
    -- `s3-) Sailor Moon S` is season 3 with the arc `S`, `Sword Art Online
    - Alicization · 2018` is an arc called `Alicization` in a sub-series
    folder with no season word at all.  A bracketed year, a release tail, a
    trailing `Episodes` and a bare roman numeral (`Sword Art Online II`) are
    not arcs: none of them says anything the catalogue cannot say again.
    """
    text = _LEADING_GROUP_RE.sub("", str(folder_name or ""))
    text = _ANY_YEAR_RE.sub(" ", text)
    m = _SEASON_WORD_RE.search(text)
    if m is not None:
        # An arc may stand on either side of the season word: `Season 20 -
        # Wano Country`, but also `Sailor Moon S/s3` never does -- so the
        # right-hand side is the arc, and the series' words are cut from it.
        after = text[m.end():]
    elif show_title:
        after = text
    else:
        return ""
    after = _BRACKET_YEAR_RE.sub("", after)
    # `Diamond And Pearl Episodes (480p DVD Rips)`, `Nomad + Extras [npz]`:
    # a release note or a group tag in brackets goes; the arc in front of it
    # stays.  Same rule as `_clean_tail`: a bracketed phrase is kept.
    after = _clean_tail(after)
    if show_title:
        cut = _letters_prefix_cut(after.strip(" ._-)]"), show_title)
        if cut != after:
            after = cut.strip(" ._-)]")
        elif m is None:
            # A sub-series folder that does not start with the series' own
            # name is somebody else's naming, not an arc.
            return ""
    if show_title:
        after = _BARE_YEAR_RE.sub(" ", after)
    after = _EPISODES_WORD_RE.sub("", after.strip()).strip(" ._-)]")
    # `Megalobox 2 - Nomad + Extras`: the series' own sequel number and a
    # note that the folder holds extras say nothing about the arc.
    after = re.sub(r"^(?:[ivx]{1,5}|\d{1,3})(?![\w])[\s._-]*", "", after, flags=re.I)
    after = re.sub(r"[\s._-]*[+&]?[\s._-]*\bextras?\b\s*$", "", after, flags=re.I)
    after = re.sub(r"\s+", " ", after).strip(" ._-)]")
    if not after or _RELEASE_JUNK_RE.search(after):
        return ""
    if _ROMAN_OR_NUMBER_RE.match(after):
        return ""
    return after


_NUMBER_RANGE_RE = re.compile(r"\b\d{1,4}\s*-\s*\d{1,4}\b")


def variant_tag(origin_folder: str, stem: str, show_title: str) -> str:
    """The words that tell this copy of an episode from the others.

    Drawn from where the household kept it -- `Episode 001-206 Uncropped
    (480p)` says *Uncropped 480p* -- and from the release brackets in its own
    name -- `(1080p - DSNP Web-DL)` -- because those are the only two places
    a copy's identity was ever written down.  Empty when neither says
    anything, in which case the copies cannot be told apart and are held.
    """
    words = []
    folder = _LEADING_GROUP_RE.sub("", str(origin_folder or ""))
    folder = _ANY_YEAR_RE.sub(" ", folder)
    folder = _SEASON_WORD_RE.sub(" ", folder)
    folder = _NUMBER_RANGE_RE.sub(" ", folder)
    folder = _EPISODES_WORD_RE.sub(" ", folder + " ")
    folder = re.sub(r"\b(?:episodes?|eps)\b", " ", folder, flags=re.I)
    folder = _letters_prefix_cut(folder.strip(" ._-()[]"), show_title)
    for m in re.finditer(r"[^\s\(\)\[\]_.,]+", folder):
        w = m.group(0).strip("-")
        if w and not _ROMAN_OR_NUMBER_RE.match(w) \
                and _letters(w) not in _letters(show_title):
            words.append(w)
    for m in _BRACKET_GROUP_RE.finditer(str(stem or "")):
        inner = m.group(0)[1:-1]
        if _RELEASE_JUNK_RE.search(inner):
            for w in re.findall(r"[^\s,]+", inner):
                w = w.strip("-_")
                if w and w not in words:
                    words.append(w)
    return " ".join(words)


# ----------------------------------------------------- describing a change

#: Worst first, and the order Window 9's TV side lists them in.  Same
#: principle as `CHANGE_ORDER`: the alarming classes are the small ones at the
#: top, the safe bulk is at the bottom, and a class that cannot be acted on
#: at all is first.
TV_CHANGE_ORDER = (
    "two copies, one name",            # held: a film the film archive has
    "two files, one episode",          # held: the match is wrong, not the name
    "two episodes in one file",        # held: a double the catalogue cannot settle
    "a title would be lost",           # held: the target says less than the name
    "a different series name",         # the prefix says another show -- unticked
    "a series gets its own folder",    # files leave a shared folder -- unticked
    "already in the film archive",     # an identical copy; the source goes -- unticked
    "a copy gets a variant tag",       # a second copy of an episode -- unticked
    "the episode code would change",   # S/E code moves by evidence -- unticked, with why
    "the season would change",         # S/E code moves -- unticked, with why
    "films leave the series folder",   # a move to the film archive -- unticked
    "the series would be renamed",     # a folder row per series -- unticked
    "extras to Season 00",             # a move -- unticked
    "episodes into a season folder",   # a folder is created -- unticked
    "a season folder would be merged", # into one that already exists -- unticked
    "a season folder would be renamed",  # folder rows -- ticked if punctuation
    "an extra gains its season",       # `Season 03 - ` in front -- ticked
    "the series prefix",               # a tag or an arc dropped from the front
    "the episode title differs",       # ticked
    "the episode title would be added",  # ticked
    "punctuation only",                # ticked -- the safe bulk
)

#: Which classes arrive ticked.  Anything that MOVES a file, anything that
#: renames a folder for more than punctuation, and anything where the match
#: might be wrong arrives unticked; the person ticks the class as a block.
TV_TICKED_BY_DEFAULT = frozenset({
    "the episode title differs", "the episode title would be added",
    "punctuation only", "a season folder would be renamed",
    "the series prefix", "an extra gains its season",
})

_YEAR_WORD_RE = re.compile(r"^(?:19|20)\d\d$")
_TRIVIAL_WORD_RE = re.compile(r"^(?:[a-z]{1,2}|[ivx]{1,4}|\d{1,3})$")


def _prefix_kind(current_prefix: str, target_prefix: str) -> str:
    """Is the name in front another show, or this show with a tag on it?

    `[drgn] Sailor Moon R` in front of `Sailor Moon · 1992` is the same show
    with a release tag and an arc letter; `Fantasy Island · 1977` in front of
    `Fantasy Island · 2021` is a wrong match wearing the same words.  The
    year decides the second; for the first, every word the target has must be
    in the current name, and whatever the current name has over and above it
    must be trivial -- a tag, a single letter, a roman numeral, a number.
    `[drgn] Sailor Moon Crystal` fails that on *Crystal*, which is the point:
    Crystal is a different show, and a word left over is how it says so.  A
    name with nothing in front at all (`01. The Evil Spirit`) contradicts
    nothing and is the prefix class.
    """
    cur = _BRACKET_GROUP_RE.sub(" ", current_prefix.lower())
    here = set(re.findall(r"[a-z0-9]+", cur))
    if not here:
        return "the series prefix"
    there = set(re.findall(r"[a-z0-9]+", target_prefix.lower()))
    here_year = {w for w in here if _YEAR_WORD_RE.match(w)}
    there_year = {w for w in there if _YEAR_WORD_RE.match(w)}
    if here_year and there_year and here_year != there_year:
        return "a different series name"
    wanted = there - there_year
    if wanted and wanted <= here:
        leftover = here - wanted - here_year
        if all(_TRIVIAL_WORD_RE.match(w) for w in leftover):
            return "the series prefix"
    # `ReZERO` in front of `Re - Zero - Starting Life in Another World`,
    # `[npz] Megalobox` in front of `Megalo Box`: the same letters with the
    # spaces in different places, or the target's letters starting with
    # everything the current name has.
    here_run = "".join(w for w in re.findall(r"[a-z0-9]+", cur)
                       if not _YEAR_WORD_RE.match(w))
    there_run = "".join(w for w in re.findall(r"[a-z0-9]+", target_prefix.lower())
                        if not _YEAR_WORD_RE.match(w))
    if len(here_run) >= 5 and there_run.startswith(here_run):
        return "the series prefix"
    return "a different series name"

#: Held, never tickable.
TV_HELD = frozenset({"two copies, one name", "two files, one episode",
                     "two episodes in one file", "a title would be lost"})


def classify_tv_change(current_stem: str, target_stem: str,
                       library_season, library_episode) -> str:
    """Which of `TV_CHANGE_ORDER` a FILE rename is, by field.

    **By field, not by string.**  `classify_change` compares two whole names,
    which is right for a film and wrong here: a fixed prefix and a fixed code
    dominate the character count, and it filed *adding an episode title* as
    "a different title" 2,527 times.  A television name is a tuple --
    (series prefix, code, episode title) -- and the class is which member
    moved, worst member first.  A code that moved -- a season, an episode
    number, a double that the catalogue read as one episode -- is its own
    class, because it is the class where a wrong match shows.
    """
    here = split_episode_name(current_stem)
    there = split_episode_name(target_stem)
    if here["code"] and library_season is not None and here["season"] is not None \
            and int(here["season"]) != int(library_season):
        return "the season would change"
    if here["code"] and there["code"] and here["episode"] is not None \
            and there["episode"] is not None:
        if (int(here["episode"]) != int(there["episode"])
                or (here["episode_end"] or None) != (there["episode_end"] or None)
                or (here["segment"] or "") != (there["segment"] or "")):
            return "the episode code would change"
    if here["tail"] and not there["tail"]:
        return "a title would be lost"
    if _letters(here["prefix"]) != _letters(there["prefix"]):
        prefix_kind = classify_change(here["prefix"], there["prefix"])
        if prefix_kind in ("a different title", "a word or two"):
            return _prefix_kind(here["prefix"], there["prefix"])
    if here["tail"] and there["tail"] \
            and _letters(here["tail"]) != _letters(there["tail"]):
        return "the episode title differs"
    if not here["tail"] and there["tail"]:
        return "the episode title would be added"
    return "punctuation only"
