"""Cinéma — the theme.  One system; the whole app reads it.

    §1–§8   THE FACET SYSTEM.  Colour, space, shape, type, the film wash,
            the home page's frame and its per-component tokens.
    §9      WINDOW CHROME.  The three real OS windows' sizes and the splash
            timing.  Never part of the visual system — these are the shells
            the theme paints into, and they outlive any palette.

The brass palette that used to sit at the bottom of this file is gone: every
live widget now reads §2 roles, so there is nothing left to supersede.  What
is *not* yet ported is the type scale — §5 is written and read by nobody,
because the only screens built so far (splash, home page, settings) are all
placeholders Facet replaces or deletes.  Their font sizes stay hard-coded in
their widget modules rather than being promoted into roles the design never
specified.  See ``LAYOUT.md`` §3.

**How to extend this to a new screen.**  Take a colour from §2, a gap from
§3, a shape and a stroke from §4, a text style from §5.  If nothing fits, add
a *role* here — never a literal in a widget module.  A hex code or a font
size inside a widget is the specific bug this file exists to prevent.  New
screens may add §8 component tokens; they must not add §1 primitives.  A
second accent or a fourth grey is where the screen stops reading as one
system.

Units: every number in §1–§8 is a **pixel at the 1440 × 900 reference
artboard**.  Qt font APIs default to points; set §5 sizes with
``QFont.setPixelSize()`` rather than rounding them into a point size here.
"""

from typing import NamedTuple

# =============================================================== §1 PRIMITIVES
# The only place a literal colour appears.  Nothing outside §2 reads these;
# widgets never see a primitive, only a role.

_INK_000 = "#0F1116"    # one step under the page — the splash card
_INK_100 = "#14161B"    # page ground
_INK_200 = "#1C1F27"    # raised control surface
_INK_300 = "#262A33"    # control surface, hovered

_PAPER_900 = "#EDEFF3"  # brightest text
_PAPER_600 = "#8A909C"  # secondary text — also the tint every hairline uses
_PAPER_500 = "#7C8290"  # tertiary text
_PAPER_MAX = "#FFFFFF"  # only ever on top of accent

_BLUE_500 = "#4E7BFF"

# **The second hue, and the app's first.**  Everything above it is ink, paper
# or the one blue; this was the only other colour in the program until
# _AMBER_500 below, which is its neighbour and never appears without it.  It was
# MEASURED rather than picked, against the accent it has to sit beside: its
# relative luminance is 0.244 to _BLUE_500's 0.229, so the two read at the same
# weight and neither out-shouts the other, and it comes out at 4.6:1 on
# SURFACE_CONTROL against the accent's own measured 4.4:1.  A brighter red
# would have made "remove" the loudest thing on a screen it appears on 128
# times at once.
_RED_500 = "#EB5157"

# **The third hue**, added 2026-11-30 for one mark (§23.4b).  It could NOT be
# measured to the red's weight the way the red was to the blue's: a yellow at
# their 0.23–0.24 luminance is olive, and the point of it is to read as yellow
# beside a red.  So it is brighter — 0.418, 7.35:1 on SURFACE_CONTROL — and the
# cost is paid by scarcity instead: it is drawn on one diamond and one figure
# per pair, never on a fill, a label or a whole row.
_AMBER_500 = "#D4A72C"

# **The fourth**, added 2026-12-26 for the other half of that mark (Ian: a
# 720p spare must not wear the colour of an exact duplicate).  Orange, midway
# between its two neighbours in hue, because that is what it means: less
# certain than the red, and never the keeper.
_ORANGE_500 = "#F0863A"

# The one tint.  Every line, border and track in the design is this colour at
# a different alpha — which is why the screen reads as one material rather
# than a pile of greys.  Kept as channels because QPainter wants them and Qt
# stylesheets want the string form.
_TINT = (138, 144, 156)          # == _PAPER_600
_A_LINE = 0.32
_A_TRACK = 0.24


def _rgba(rgb, a):
    """``(r, g, b), alpha 0–1`` → the Qt-stylesheet string form."""
    return "rgba(%d,%d,%d,%g)" % (rgb[0], rgb[1], rgb[2], a)


def _rgba8(rgb, a):
    """Same pair as 0–255 channels, which is what ``QColor(*t)`` wants."""
    return rgb + (round(a * 255),)


# ========================================================== §2 SEMANTIC ROLES
# What a colour is *for*.  This is the layer widgets import.

SURFACE_DEEP = _INK_000        # splash card; darker than any page
SURFACE_PAGE = _INK_100        # every page ground: home, explore, settings body
SURFACE_CONTROL = _INK_200     # any raised control — settings diamond, icon
                               # buttons, secondary pill, watchlist chip
SURFACE_CONTROL_HOVER = _INK_300

TEXT_PRIMARY = _PAPER_900      # titles, tile names, rank numerals
TEXT_SECONDARY = _PAPER_600    # episode line, glyphs, micro labels
TEXT_TERTIARY = _PAPER_500     # tile meta, "47 MIN LEFT"
TEXT_ON_ACCENT = _PAPER_MAX    # anything sitting on accent

ACCENT_BASE = _BLUE_500        # progress fill, Explore fill, Resume fill,
                               # legend numerals, bullets, underlines, hot state

# **The system still holds exactly one accent, and this is not a second one.**
# That sentence is a rule and not an observation — ``EntryEnjoymentSegment``
# turned down red / yellow / green on its strength and encoded its scale in
# FORM instead — so a second hue has to say why it is not what the rule
# forbids.  It is not: it never marks state, selection, focus or a scale.  It
# means one thing, on one kind of control: **this removes something.**  Today
# that is the bin inside a watchlist tile's chip and the underline under the
# text action that armed it (§9.12), and nothing else may take it.
#
# It is ALSO not the error role §17.6 says is owed, and the name is the whole
# reason.  An error is a state the app is IN; destructive is what a control
# DOES.  When the error role lands it takes THIS primitive under its own name,
# so the palette still holds one negative hue and a widget still imports a role
# that says what it is for — which is exactly the arrangement LINE_CONTROL,
# LINE_SECTION and LINE_TRACK already have with one tint at three alphas.
DESTRUCTIVE_BASE = _RED_500    # a control that removes something

# **Caution is the destructive hue's neighbour, not a second accent.**  It
# marks the copy worth KEEPING when the row directly below it is in
# SPARE_BASE — the 1080p above a surplus 720p in Tidy Names (§23.4b).
# Like the red it never marks state, selection, focus or a scale, and it is
# never used on its own: a caution mark with no orange beneath it means nothing.
CAUTION_BASE = _AMBER_500      # the copy to keep, above the one that goes
SPARE_BASE = _ORANGE_500       # the 720p below it; an exact duplicate is red

LINE_CONTROL = _rgba(_TINT, _A_LINE)   # control borders
LINE_SECTION = _rgba(_TINT, _A_LINE)   # the rule running off a rail head
LINE_TRACK = _rgba(_TINT, _A_TRACK)    # unfilled progress

LINE_CONTROL_RGBA = _rgba8(_TINT, _A_LINE)   # QPainter form of the same two
LINE_TRACK_RGBA = _rgba8(_TINT, _A_TRACK)

# --- state, written once so twenty controls cannot drift --------------------
# hover  SURFACE_CONTROL → SURFACE_CONTROL_HOVER; glyph and border → ACCENT_BASE
# focus  the hover treatment, plus a FOCUS_RING_W accent hairline
# press  the shape shrinks by PRESSED_INSET; no colour moves
#
# SURFACE_CONTROL_HOVER is the one invented value here: the design says
# "lightens one step" and gives no number.  It is _INK_200 stepped by the same
# +10/+11/+12 the old brass palette used, so the app's hover feel survived the
# repaint unchanged.

# Contrast, measured on SURFACE_PAGE: TEXT_TERTIARY ≈ 4.6:1, TEXT_SECONDARY
# ≈ 5.6:1, ACCENT_BASE ≈ 4.4:1.  Accent text clears AA only at T_MICRO, and
# only because that role is 600-weight and tracked +2.6.  Any accent text that
# loses either needs a lighter accent for that use.

# ============================================================= §3 SPACE SCALE
# One ladder.  Component-internal optical nudges (9, 11, 13, 22, 30, 36) are
# deliberately *not* here — they sit on the component in §8, because promoting
# them would imply other screens should reach for them.

SP_HAIR = 3     # tile title → tile meta
SP_XS = 6       # chip inset
SP_S = 8        # thumbnail → title
SP_SM = 10      # micro-label clearance; rail end-control spacing
SP_M = 12       # action-row spacing
SP_ML = 14      # tile → tile
SP_L = 18       # inside the resume text column
SP_XL = 20      # rail → rail
SP_2XL = 26     # Top 4 legend → triangles
SP_3XL = 34     # band → band
SP_PAGE = 40    # page padding, all four sides

# ============================================================ §4 SHAPE FAMILY
# The organising constraint: *nothing on the screen is a rectangle except the
# tiles in the two rows.*  Everything else comes from one family, so the
# family is enumerated here instead of being redrawn per widget.
#
#   DIAMOND   square on its point   settings, play, icon buttons, +, hero
#   HEX       elongated hexagon     Filter, Hide, Search, Resume, Start over —
#                                   and, stood on end, the Explore and Log tabs
#   TRIANGLE  —                     top-four block, progress marker, bullets
#
# Rectangles are legal in exactly one place: the 16:9 tile thumbnail, where
# the shape is doing real work and there are enough of them that anything else
# would read as noise.  Two consequences look like bugs and are not — "See
# all" and "Add title" are underlined text with no box (a box would be a
# rectangle), and progress is a hairline with a triangular marker rather than
# a rounded bar.

SHAPE_ICON = 44        # chevron diamonds — also the floor for any hit target
SHAPE_ACTION = 48      # pills and the + diamond
SHAPE_NAV = 56         # a header hexagon across its SHORT axis: Filter, Hide and
                       # Search are 56 tall, the two page tabs 56 wide
SHAPE_ENTRY = 60       # settings diamond
SHAPE_HERO = 272       # resume hero diamond

HIT_MIN = SHAPE_ICON   # the floor for a control with no drawn outline.  One
                       # that has an outline is clickable exactly inside it,
                       # however small (Ian, 2026-12-25; LAYOUT.md §6)

HEX_NOTCH = 20         # how far the hexagon's point cuts in, each end
HEX_PAD_H = 30         # padding inside a hexagon pill, along its long axis

BORDER_W = 1.5         # inset border on a control surface
RULE_W = 1             # section rule
UNDERLINE_W = 1.5      # the text actions' accent underline
PROGRESS_W = 2         # the resume hairline
TILE_PROGRESS_W = 3    # strip along a recently-watched thumbnail
PRESSED_INSET = 1
FOCUS_RING_W = 1
#: The accent bar at a row's leading edge that says **this is the selected
#: one**.  The Log ledger's lit row drew it as a bare ``2`` and Manage Data's
#: root list became the second caller on 2026-08-25 — at which point §16's
#: rule applies: one name for one thing, or the two drift by a pixel.
ROW_MARK_W = 2

#: What a control that **cannot be pressed yet** is painted at.
#:
#: Measured, and it replaced a state that was invisible: a gated hexagon used
#: to keep ``SURFACE_CONTROL`` and merely drop its border to ``LINE_TRACK`` and
#: its label to ``TEXT_TERTIARY``, which on this ground is a **mean difference
#: of 0.86/255** — so Manage Data's whole gate model, the thing §11.4.8 calls
#: "the window telling you which button is next", could not be seen at all.
#: At 0.45 the worst-case difference is 79/255 and it lands on the *label*,
#: which is the part the eye reads.
#:
#: **The one use of opacity in the app**, and it is deliberate rather than
#: careless: every other state in §2 is a swap between named tokens.  A gated
#: control is the one state that is not a different *role* but the same role
#: turned down, and spelling it as a token swap would need a parallel palette
#: of dimmed inks — which is how a design system doubles.
GATED_OPACITY = 0.45

# ============================================================== §5 TYPE SCALE
# One family.  The hierarchy is carried by a single 800 at size against a
# floor of 600 and below; there is no second display face, and adding one
# would flatten it.
#
# UI_FAMILIES is live.  The roles below are not: see the module docstring.

UI_FAMILIES = ["Epilogue", "Helvetica Neue", "Segoe UI", "DejaVu Sans", "sans-serif"]


class TypeRole(NamedTuple):
    px: float        # pixel size at the 1440 × 900 reference
    weight: int      # CSS weight; Qt wants QFont.Weight(weight)
    tracking: float  # px, QFont.AbsoluteSpacing
    upper: bool      # uppercased at paint time, never in the stored string
    leading: float   # line-height multiplier


T_DISPLAY = TypeRole(40, 800, -1.2, False, 1.04)   # resume title — the only 800 at size
T_SECTION = TypeRole(15, 600, 1.4, True, 1.0)      # rail heads
T_MICRO = TypeRole(10, 600, 2.6, True, 1.0)        # RESUME WATCHING · TOP FOUR · 47 MIN LEFT
T_BUTTON = TypeRole(11.5, 600, 1.6, True, 1.0)     # every button label and text action
T_TILE_TITLE = TypeRole(12.5, 600, 0.1, False, 1.0)
T_TILE_META = TypeRole(10.5, 400, 0.3, False, 1.0)
T_BODY = TypeRole(13, 400, 0.0, False, 1.4)        # episode line
T_NUMERAL = TypeRole(18, 800, 0.0, False, 1.0)     # rank inside a triangle
T_LEGEND = TypeRole(11, 800, 0.0, False, 1.0)      # rank in the Top 4 legend

# T_LEGEND is the ninth role and the design's only 11 px text.  The Top 4 rank
# appears at two sizes for one reason: inside a triangle it is a caption on a
# picture (T_NUMERAL, 18), while in the legend beside it it is a list marker
# standing against a 12.5 px title, and at 18 it would out-shout the title it
# is marking.  Nothing else may use it — a second caller means the role is
# misnamed, not that the scale grew.


# ================================================================ §6 THE WASH
# Thumbnails without image assets.  Every poster, tile and hero is generated
# the same way, so one painter serves all of them and the project keeps its
# zero-asset rule.  Item *n* always resolves to the same colour and motif,
# which is what makes a title recognisable across both rails.
#
#   layer 1  two-stop linear gradient at WASH_ANGLE
#   layer 2  one flat-polygon motif, low opacity
#   layer 3  WASH_VIGNETTE
#
# All eight motifs are straight-edged on purpose: they survive being clipped
# into a triangle, a diamond or a rectangle without looking broken, which is
# the only reason the §4 shape rule is affordable at all.

WASH_HUES = (266, 18, 198, 42, 320, 152, 6, 214)   # index n mod 8
WASH_HUE_OFFSET = 0        # per-theme rotation; Facet takes the table straight
WASH_SAT = (40, 34)        # % at stop 0 → stop 1
WASH_LIGHT = (38, 13)      # %
WASH_ANGLE = 140           # degrees
WASH_MOTIFS = ("peak", "horizon", "rake", "levels", "chevrons",
               "cross", "steps", "fan")
WASH_VIGNETTE = "inset 0 -20px 32px -18px rgba(0,0,0,.75)"

# ============================================================== §7 PAGE FRAME
# The home page is one vertical flex column inside the content box; only the
# Explore button is positioned absolutely.  BAND_RAILS is the flexible band —
# it absorbs rounding, and it is the first thing to compress.
#
# This is the *design's* reference artboard.  What the window actually opens
# at is §9, and the two disagree — see LAYOUT.md §13.

REF_W, REF_H = 1440, 900
CONTENT_W, CONTENT_H = 1360, 820      # REF minus SP_PAGE on all four sides

BAND_HEADER = 210      # settings · explore · Top 4
BAND_RESUME = 250      # hero + text column
BAND_RAILS = 292       # two rows of RAIL_ROW_H, SP_XL apart   (flex: 1)
# BAND_HEADER + SP_3XL + BAND_RESUME + SP_3XL + BAND_RAILS == CONTENT_H

# ======================================================== §8 COMPONENT TOKENS
# Derived, and tied to the home page's structure in ``LAYOUT.md`` §8 and
# ``ROUGH_UI_DEVELOPMENT.md`` §6.  A
# number earns a place here only when it is *composed* — a glyph inside a
# shape, a clip point, a stack of offsets — rather than picked off a scale.

# 8.1 settings — top-left, SP_PAGE from both edges.  LIVE.  Diamond and not a
# circle because the circle read as generic app chrome; the diamond ties it to
# the hero and the icon buttons so the screen reads as one system.
SETTINGS_SIZE = SHAPE_ENTRY
SETTINGS_GLYPH = 23        # the gear glyph's full width, inside the diamond

# 8.2 the two page tabs — Explore and Log, hanging from the top edge.
#
# They are the §4 hexagon **stood on end and cut by the frame**: the polygon
# starts HEX_NOTCH above y 0, so the page's own top edge takes the upper point
# off and the tab reads as descending from beyond the screen rather than as an
# object placed near the top.  Two things follow and both look like omissions:
# the cut end carries no border (there is no edge there to draw one on), and the
# tabs are the only SHAPES in the app that reach past the SP_PAGE 40 margin —
# that break is the whole effect, and the settings diamond and the Top 4 label
# still hold the margin either side of them, so the header keeps a top line for
# the tabs to cross.  (Explore's source toggle also starts left of the margin,
# at page x 20, but that is a widget box holding a label, not a shape reaching
# out of the composition — §8.6.)
#
# **Neither tab carries a glyph.**  Explore's compass did not survive the
# rotation: a glyph in a tab read down its length costs its size plus SP_SM at
# the head, which is 30 px on a 140 px tab, and it bought a mark on one of the
# pair and nothing on the other — there is no glyph in the app that means "log",
# and inventing a seventh to fill the gap is a chance to be arbitrary in a set
# of six where every one is doing real work.  Same call, same reasons, as Manage Data's
# four label-only buttons (``LAYOUT.md`` §11.4).
TAB_W = SHAPE_NAV          # 56 across, so a tab and a header hexagon are the
                           # same object turned; also comfortably over HIT_MIN
TAB_PAD = HEX_PAD_H        # 30 of clearance at each end of the VISIBLE tab —
                           # a pill's own padding, but measured differently and
                           # worth saying so: a pill's 30 runs from its point,
                           # and a tab has only one point.  The label is centred
                           # in the widget, so the clearance is equal at both
                           # ends and never under 30 — about 34 with the family
                           # measured here, more with a narrower one.  The 20 px
                           # of shape above y 0 is not padding at all.
TAB_GAP = SP_M
TAB_PAIR_W = 2 * TAB_W + TAB_GAP          # 124

# Length is TAB_PAD + label + TAB_PAD, rounded up to the next ten.  The
# DERIVATION is FILTER_W's and HIDE_W's; the rounding is not — those two are
# rounded onto an 8 px rhythm so the pair sits on one line, and a vertical pair
# shares no such line.  Fixed rather than measured for the reason those two are:
# a length taken from font metrics puts the drawn shape a few pixels off on any
# machine whose fallback family differs.  Measured here, under DejaVu Sans, the
# labels are 72.2 and 32.0 at T_BUTTON, so each tab carries about 8 px of
# headroom; a narrower face leaves more, which is the direction to fail in.  They are deliberately NOT equal: every hexagon in the app is the
# size of its own label, and a pair padded to match would be the first that is
# not.
EXPLORE_TAB_L = 140
LOG_TAB_L = 100

EXPLORE_CENTER_X = 447     # midpoint of settings' right edge (100) and legend
                           # (≈794).  The PAIR centres on this now, not one
                           # button — page-centring put the old single hexagon
                           # against the legend and left a hole on the left, and
                           # that is no less true of two.  Recompute if either
                           # neighbour moves.

# 8.3 Top 4 — interlocked, alternating direction, z descending with index
# so the group reads woven rather than merely adjacent.  Titles fit neither
# inside nor under the triangles, so they are a numbered legend to the left;
# reading order is legend-then-picture, which is the right way round for a
# chart-like element.
TOP4_TRI_BASE = 176
TOP4_TRI_H = 170
TOP4_TRI_STEP = 88         # half a base — this is the interlock
TOP4_GROUP_W = 440
TOP4_BLOCK_W = 606         # legend + SP_2XL + triangles; right-aligned to x 1400
TOP4_NUM_INSET = (14, 12)  # from the wide edge: down-pointing, up-pointing
TOP4_ROW_GAP = 9
TOP4_LEGEND_W = TOP4_BLOCK_W - SP_2XL - TOP4_GROUP_W   # 140 — what is left
TOP4_LABEL_H = 14          # the micro label's own line box, SP_SM clear of the
                           # triangles.  Settings' top edge is level with it,
                           # which is what ties the two ends of the header band.
assert TOP4_LEGEND_W == 140

# 8.4 resume — at 272 the hero is unmistakably the largest object on screen
# and still leaves the right third of the band empty, which is what stops the
# page feeling crowded.  An earlier 512 × 288 hero tipped the layout over.
HERO_SIZE = SHAPE_HERO
HERO_PLAY = 62
HERO_PLAY_GLYPH = 22
RESUME_TEXT_W = 398
RESUME_TEXT_GAP = 36
RESUME_STACK = (13, 11, 18, 22)   # label→title, title→episode, →progress, →actions
PROGRESS_LEN = 250
PROGRESS_MARKER = 9
PROGRESS_ROW_H = PROGRESS_MARKER + PROGRESS_W + 3    # 14 — marker, rule, and the
                                                     # 3 px that keeps "47 MIN
                                                     # LEFT" off the rule's cap

# The action row is the one place in the design where three widths have to add
# up to a fourth, so they are solved against it rather than measured: two pills
# and the + diamond, SP_M apart, fill RESUME_TEXT_W exactly.  A label measured
# at paint time is centred inside its pill, so a different font family changes
# the padding and never the position.
RESUME_PILL_W = 150
STARTOVER_PILL_W = 176
assert (RESUME_PILL_W + SP_M + STARTOVER_PILL_W + SP_M + SHAPE_ACTION
        == RESUME_TEXT_W)

# 8.5 rails — identical structure, different content and end action
RAIL_ROW_H = 146
RAIL_HEAD_H = 18
RAIL_HEAD_GAP = SP_SM      # 18 + 10 + 118 == RAIL_ROW_H; the gap is implied by the
                           # mockup's three heights, so it is named rather than left
                           # to be rediscovered as a 10 px hole
RAIL_TRACK_H = 118
RAIL_BULLET = (10, 14)     # accent triangle before a section name
RAIL_END_GAP = 24          # track → end controls
TILE_W = 150
TILE_THUMB_H = 84          # 150 × 84 ≈ 16:9
TILE_VISIBLE = 7           # the eighth clips at the container edge — the only
                           # cue that the rail scrolls, so never pad it away
TILE_CHIP = 22             # watchlist bookmark chip
TILE_CHIP_INSET = SP_XS

# What a tile's picture is CUT at, as opposed to drawn at — §24.  Derived from
# TILE_W for HL_STILL_CUT_W's reason: a written 300 becomes folklore the moment
# the tile changes width.
#
# **Twice the tile and never STILL_MAX_W, and the arithmetic is the argument.**
# A decoded 2,560-wide frame is 14.7 MB; a hundred tiles of those against
# stills._PIXMAP_CACHE_MAX would evict each other on every rail build and
# re-decode from disk for ever, with nothing failing — which is exactly the bug
# that raised that cache from 8 to 16 at nine frames.  At this width a tile
# pixmap is 300 x 170 x 4 = 204 KB and the whole library is ~27 MB on disk.
# This zone never zooms and never crops, so 2x for a HiDPI display is the whole
# requirement.
TILE_STILL_CUT_W = 2 * TILE_W                              # 300
assert TILE_STILL_CUT_W == 300

# ffmpeg -q:v for a tile picture, where lower is better.  4 is the strip's, for
# the strip's reason: this frame is small and looked past, not zoomed into.
# **The search window is deliberately NOT a second token** — HL_STRIP_SEARCH
# says in so many words that a pre-cut using a different window from the band's
# would put frames chosen by different rules on one film with nothing on screen
# to explain it.  §24 reads that constant rather than minting its own.
TILE_STILL_QUALITY = 4

# RAIL_TRACK_H was 108 and RAIL_ROW_H 136 until the Explore layout was drawn.
# Both were wrong and had been since the mockup: a tile measures
# TILE_THUMB_H 84 + SP_S 8 + T_TILE_TITLE 12.5 + SP_HAIR 3 + T_TILE_META 10.5
# == 118, so at 108 the meta line was clipped.  Corrected here rather than in
# ExplorePage because it is wrong on the home page's two rails too.
_TILE_STACK_H = TILE_THUMB_H + SP_S + T_TILE_TITLE.px + SP_HAIR + T_TILE_META.px
assert RAIL_TRACK_H == _TILE_STACK_H == 118
assert RAIL_ROW_H == RAIL_HEAD_H + RAIL_HEAD_GAP + RAIL_TRACK_H

TILE_PITCH = TILE_W + SP_ML        # 164 — one tile step at the reference width
RAIL_PITCH = RAIL_ROW_H + SP_XL    # 166 — rail top to rail top
RAIL_PAGE = 5                      # tiles a chevron press moves at the reference
                                   # width.  Not 7: a full viewport turn leaves
                                   # nothing on screen to navigate by, so the
                                   # paging keeps two columns — and *two columns*
                                   # is the rule, so above the reference the step
                                   # is ``count - 2`` and this is what that
                                   # expression reproduces at seven.
assert RAIL_PAGE == TILE_VISIBLE - 2

TILE_PEEK = 90                     # the eighth tile's clipped overhang
assert TILE_PEEK < TILE_W          # a peek that reached a whole tile is not a clip


def rail_metrics(row_width: int) -> tuple:
    """``(track_w, count, pitch, peek)`` for a rail row ``row_width`` px wide.

    **The rails follow the window, and the slack goes into the GAP.**  The
    window can only be wider than the 1440 artboard, never narrower, and until
    2026-08-27 nothing above the reference used the extra width: the rails
    stopped at ``CONTENT_W`` while the Top 4 block right-anchored to the real
    frame, so on a maximised window the two disagreed by however wide the
    display was.

    Tiles do NOT grow — ``TILE_W`` is 150 at every width, because a uniform
    scale takes ``T_TILE_META`` 10.5 below its legibility floor and that is the
    trade §9 already refused.  What grows is the count and the space between
    them.  The remainder that does not divide is put into ``pitch`` rather than
    into ``peek``, and that choice is the whole of this function:

        ``peek`` is the ONE cue that a rail scrolls.  Give the remainder to it
        and it ranges 90…253, so at some widths the eighth tile lands flush on
        the edge and there is no clip at all.  Give the remainder to the gap
        and the clip is 90 at every width, which is what it was drawn as.

    The cost, stated so it is not rediscovered as a fault: the gap breathes.
    Inside one bracket it runs ``SP_ML`` 14 at the bottom to 37 at the top —
    2.6× — and then resets to 14 as the next whole tile appears.  At the top of
    a bracket a rail is visibly airier than the See All grid, which keeps the
    reference pitch (§8.20).  If that ever reads wrong, the fix is to cap the
    gap here and let ``peek`` take the rest; nothing outside this function has
    an opinion about either number.

    Safe at any width, including the 100 and 640 a row is born at before its
    page hands it one: ``count`` floors at 1, so nothing here divides by zero.
    """
    track_w = max(0, int(row_width) - RAIL_END_GAP - 2 * SHAPE_ICON - SP_SM)
    runway = track_w - TILE_PEEK
    count = max(1, runway // TILE_PITCH)
    pitch = max(TILE_PITCH, runway // count)
    return track_w, count, pitch, max(0, track_w - count * pitch)


# The track at the REFERENCE width — what is left of the content box after the
# end controls.  Named ``_REF`` because no widget may read it: a rail asks
# ``rail_metrics(self.width())``.  7 × 150 + 6 × 14 == 1134, so the eighth tile
# shows 90 px and clips; the assert below is the proof that the function above
# reproduces exactly that, and it is why this change is a no-op at 1440.
RAIL_TRACK_W_REF = (CONTENT_W - RAIL_END_GAP - 2 * SHAPE_ICON - SP_SM)   # 1238
assert RAIL_TRACK_W_REF == 1238
assert rail_metrics(CONTENT_W) == (RAIL_TRACK_W_REF, TILE_VISIBLE, TILE_PITCH,
                                   TILE_PEEK)

# 8.6 explore — the header band, the source toggle, the flyouts.  Everything
# here is fixed at the 1440 × 900 reference; §9 raises the window minimum to
# match rather than making the composition reflow.
EXPLORE_AXIS_Y = 70        # the diamonds' horizontal axis.  The three hexagons
                           # centre on THIS, not on the band, which is what makes
                           # the toggle block and three 56s read as one line.
EXPLORE_RULE_Y = 132
EXPLORE_COUNT_Y = 142
EXPLORE_RAILS_Y = 178

# The TV panel hangs from the RULE, and is the one flyout given a fixed y.
# The house rule — a menu opens SP_SM below its opener, which is _toggle_menu's
# default — works for Filter and Hide, whose openers are 56 px hexagons and
# always will be.  The source
# toggle's height is now partly a font measurement (see SRC_LABEL_H below), so
# taking the panel's y off it would make a page coordinate move by a pixel or
# two between machines.  It lands on EXPLORE_RULE_Y on this one; pinning it
# there is the same position on all of them.
EXPLORE_SUBCAT_Y = EXPLORE_RULE_Y

SRC_STEP = 44              # the interlock — and therefore the hit split.  The
                           # diamond behind is left ~44 px wide at its widest,
                           # exactly HIT_MIN.  Changing this eats a hit target.
SRC_LABEL_GAP = SP_S
SRC_W = SHAPE_ENTRY + SRC_STEP     # 104 — the two DIAMONDS, and nothing else.
                                   # Every other page position is measured from
                                   # this, not from the widget: see SRC_BLOCK_W.

# The label box, and why the widget is wider than the diamonds it holds.
#
# A label is centred under its own diamond, and "MOVIES" at T_MICRO measures
# ≈59 against a 60 px diamond — then ``draw_text`` shifts a centred tracked
# string half a tracking step left, which put the M's stem about a pixel outside
# the widget and Qt clipped it off.  The box was two pixels short vertically as
# well: 60 + 8 + 12 is 80 against a widget that was 78.
#
# Both are the same mistake — sizing the widget to the DIAMONDS when the LABELS
# are the widest and lowest thing in it.  So the block is the diamonds plus a
# SRC_OVERHANG each side, and the page moves it left by that overhang so the
# diamonds still land on SP_PAGE.  Filter is still SP_PAGE + SRC_W + SP_2XL,
# because SRC_W still means the diamonds.
#
# ONE other thing on the page moved, and it is worth knowing which.  The TV
# subcategory panel opened SP_SM below the WIDGET, so growing the widget by
# four took the panel from y 128 to y 132 — which is EXPLORE_RULE_Y, and it
# looks right there, the panel hanging off the rule.  It is kept and PINNED
# (EXPLORE_SUBCAT_Y above) rather than left to follow a height that is now
# partly a font measurement.
SRC_LABEL_W = SHAPE_ENTRY + 2 * SP_XL      # 100 — room for a label 40 px wider
                                           # than its diamond before anything
                                           # can clip, on any fallback family
SRC_LABEL_H = round(T_MICRO.px) + 4        # 14 — a line box, not the type size.
                                           # This is the FLOOR: SourceToggle
                                           # measures the font and takes the
                                           # larger, the AccountNameField rule
SRC_OVERHANG = (SRC_LABEL_W - SHAPE_ENTRY) // 2          # 20
SRC_BLOCK_W = SRC_W + 2 * SRC_OVERHANG                   # 144
EXPLORE_BAND_H = SHAPE_ENTRY + SRC_LABEL_GAP + SRC_LABEL_H   # 82
assert (SRC_BLOCK_W, EXPLORE_BAND_H) == (144, 82)

FILTER_W = 168             # glyph + SP_SM + label + HEX_PAD_H each end, rounded
HIDE_W = 152               # up so the pair sits on one rhythm
SEARCH_W = 340
HEX_GLYPH = 18             # the glyph inside a header hexagon

MENU_CHAMFER = HEX_NOTCH   # flyout corners: top-left and bottom-right only
MENU_ROW_H = SHAPE_ICON    # a flyout row is also its own HIT_MIN floor
MENU_PAD = (22, SP_SM)     # horizontal inside a row; vertical above/below the list
MENU_W_HIDE = 248
MENU_W_FILTER = 210
MENU_W_SUB = 210           # Filter's submenu, and the TV subcategory panel —
                           # §9.11 sizes the first and is silent on the second
MENU_HOVER_MS = 160        # submenu close delay, so a diagonal mouse path from
                           # a dimension row to its submenu does not dismiss it
MARK_SIZE = 14             # the painted indicator.  A DIAMOND, not a square:
                           # §4 allows exactly one rectangle and the tile has it.

HOME_GLYPH = (28, 15)      # one sheet of the Home stack, w × h.  Two Facet
                           # hexagons offset by HOME_GLYPH_STEP.  Their ends are
                           # notched at half the height in the widget, not at
                           # HEX_NOTCH — 20 is a 168 px pill's number and would
                           # swallow a 28 px sheet whole.
HOME_GLYPH_STEP = (8, 7)   # how far the back sheet sits behind the front.  The
                           # same interlock idea as SRC_STEP: enough to read as
                           # two, little enough to still read as one control.
HOME_GLYPH_W = 1.8         # glyph stroke, matching the search glyph's lens.
                           # BORDER_W's 1.5 goes thin against the filled front.
HOME_SCRIM = 132           # radial page-coloured falloff under the Home button so
                           # it reads as an overlay rather than a collision

HIGHLIGHT_H = 220          # the blank band a tile click opens above its row
HIGHLIGHT_GAP = SP_SM

# 8.7 home — where §7's three bands actually land inside the page.  Derived,
# not measured: the band heights are §7's and the padding is SP_PAGE, so these
# three numbers exist only so that the page and the smoke test cannot each do
# the addition and get different answers.
HOME_HEADER_Y = SP_PAGE                                   # 40
HOME_RESUME_Y = HOME_HEADER_Y + BAND_HEADER + SP_3XL      # 284
HOME_RAILS_Y = HOME_RESUME_Y + BAND_RESUME + SP_3XL       # 568

# What the two rails actually measure, which is 20 px more than §7's BAND_RAILS
# and not a mistake in either place.  BAND_RAILS is the artboard's number, and
# the artboard was drawn with a 136 px row; §8.5 then corrected RAIL_ROW_H to
# 146 because a tile's own parts add up to 118, not 108, and the meta line was
# being clipped.  Ten pixels a row, twice, comes out of the page's bottom
# margin: the rails end at 880 rather than 860, so Home's bottom margin is 20
# where its other three are SP_PAGE.  The alternative was closing the band gaps
# from SP_3XL to 24, which is off the §3 ladder and would have moved the hero
# to within 3 px of the first rail — the rails are §7's flexible band, so the
# rails are where the correction lands.
HOME_RAILS_H = 2 * RAIL_ROW_H + SP_XL                     # 312
HOME_RAILS_BOTTOM = HOME_RAILS_Y + HOME_RAILS_H           # 880
assert HOME_RAILS_H == BAND_RAILS + 2 * SP_SM
assert HOME_RAILS_BOTTOM < REF_H

# The hero is 272 in a 250 band — the design says both, and the 22 px is real.
# It is centred on the band, so it bleeds 11 px into each SP_3XL spacer and
# leaves 23 px clear either side.  Recorded because it looks like an off-by-one
# every time someone re-adds the band heights.

# What a highlight costs.  HIGHLIGHT_H + HIGHLIGHT_GAP + RAIL_ROW_H is 376,
# and no arrangement of §7's bands leaves 376 below the header: the rails band
# is 292, and even spending the bottom page margin only reaches 332.  So while
# a band is open the rails take the whole page below the header and the resume
# block is not drawn.  The header never moves — the page must not be able to
# lose its own navigation to a tile click.
HOME_RAILS_OPEN_Y = HOME_RESUME_Y
HOME_RAILS_OPEN_H = HOME_RAILS_H + HIGHLIGHT_H + HIGHLIGHT_GAP    # 542
assert HIGHLIGHT_H + HIGHLIGHT_GAP + RAIL_ROW_H > BAND_RAILS + SP_PAGE
# …and that borrowed space is enough for BOTH rows plus the band, which is why
# the row that was not clicked does not have to be hidden as well.
assert HOME_RAILS_OPEN_Y + HOME_RAILS_OPEN_H <= REF_H - SP_PAGE

# 8.8 settings — the settings window's screens and the Manage Data window.
# Everything here is composed from the ladders above: no new colour, no new
# font size, no new shape.  ``LAYOUT.md`` §11 records the reasoning; what is
# recorded here is the arithmetic, so the windows and the smoke test cannot
# each do the addition and get different answers.
SET_PAD = SP_2XL           # 26 — the §3 rung nearest the 28/24 the placeholder
                           # hard-coded, so nothing jumps now the design has
                           # reached this window.  One padding, three windows.
SET_TITLE_H = RAIL_HEAD_H  # 18 — a screen title's line box is a rail head's
SET_ROW_H = MENU_ROW_H     # 44 — and MENU_ROW_H is HIT_MIN, so a row is its
                           # own hit-target floor.  That is why the flyouts
                           # chose it, and why the settings rows inherit it.
assert SET_ROW_H == HIT_MIN

# The three navigation kinds (§11.1).  Neither mark is invented: the triangle
# is RAIL_BULLET pointed, and the sheets are HOME_GLYPH's own idea — a page
# behind a page — at row scale.
SET_INDICATOR = RAIL_BULLET        # (10, 14) triangle, pointing
SET_SHEET = (20, 14)               # one sheet of the "opens a window" mark
SET_SHEET_STEP = (5, 4)            # how far the back sheet sits behind it
SET_SHEET_CHAMFER = 4              # panel()'s cut at a sheet's scale.
                                   # MENU_CHAMFER's 20 is a 248 px flyout's
                                   # number and would swallow a 20 px sheet.
SET_MARK = MARK_SIZE               # 14 — the flyouts' chosen-option diamond,
                                   # reused for the live account

# The account NAME is an editable field, not a painted string (§11.2), so it
# needs a box: T_DISPLAY's own line box plus the clearance and rule that
# TextAction already uses to say "this can be acted on".  This is the design's
# number and the widget's FLOOR, not its height: T_DISPLAY's 1.04 leading is
# tighter than any real font's line box (DejaVu 46, Segoe UI 53 at 40 px), and
# a QLineEdit shorter than its font clips the text.  AccountNameField measures
# the font and takes the larger; AccountScreen reads the widget's height.
SET_ACCOUNT_NAME_H = 46
assert SET_ACCOUNT_NAME_H == round(T_DISPLAY.px * T_DISPLAY.leading
                           + SP_HAIR + UNDERLINE_W)

# The screen header band: title + SP_SM + rule + SP_XL.  Every screen spends
# this and none spends more, which is what lets the back control live inside
# it without costing any screen content height.
SET_HEADER_H = SET_TITLE_H + SP_SM + RULE_W + SP_XL          # 49

# What the settings root costs, and the proof it fits.  The stretch between
# the rows and the foot is what pins Close App to the bottom.
SET_ROOT_ROWS = 6                  # Acc Settings · Playback · Remote ·
                                   # Startup · Swap Acc · Manage Data.  Four
                                   # since 2026-09-05 — §11.1 said "four
                                   # items only" counting Close App; the
                                   # Playback screen (§11.9) made a fourth
                                   # row, the Remote screen (§11.10,
                                   # 2026-09-06) a fifth, and the Startup
                                   # screen (§11.11, 2026-09-20) a sixth.
SET_FOOT_H = RULE_W + SP_M + SET_ROW_H                       # 57
SET_ROOT_FIXED_H = SET_HEADER_H + SET_ROOT_ROWS * SET_ROW_H + SET_FOOT_H
assert SET_ROOT_FIXED_H == 370

# The Playback screen's flyout (§11.9): the longest row is "Dolby Digital ·
# DTS · TrueHD · DTS-HD", which MENU_W_HIDE's 248 elides.  SEARCH_W's 340 is
# the app's other wide panel and fits it with the mark.
PLAYBACK_MENU_W = SEARCH_W

# The player's audio and subtitle flyouts (§18.19).  A disc rip can announce
# a dozen audio tracks and thirty subtitle streams; the panel opens UPWARD
# from the transport band and a 30-row one runs 1,340 px — past the top of
# a 900 px window, with the rows it cannot show simply gone.  Ian's number:
# past six rows the panel holds its height and the wheel moves the rows,
# the same cue the Hide menu's countries use.
PLAYER_TRACK_ROWS = 6

# The Remote screen (§11.10).  One CHOICE row (On / Off — Playback's idiom,
# so the reader already knows it), then painted lines: the address, the
# pairing code in T_DISPLAY (a code read across a room is set like the hero
# title, not like a meta line), and up to REMOTE_DEVICE_ROWS paired screens
# on TOP4_LINE_H lines with a Revoke action on each.  The menu is MENU_W_SUB
# because "Off" needs no width.  REMOTE_NOTE_LINES is what the sentence at
# the foot may spend, counted so the screen fits at the window minimum.
REMOTE_MENU_W = MENU_W_SUB
REMOTE_LINE_H = round(T_TILE_TITLE.px * T_TILE_TITLE.leading) + SP_M   # 24 — TOP4_LINE_H's sum, restated because that token is defined further down
REMOTE_CODE_H = round(T_DISPLAY.px * T_DISPLAY.leading) + SP_S   # 50
REMOTE_DEVICE_ROWS = 4
REMOTE_REVOKE_W = 72

# The confirm panel (§11.6) — the app's only modal surface.
CONFIRM_W, CONFIRM_H = 380, 138
CONFIRM_BTN_W = 120                # the accent hexagon; Cancel is a TextAction
CONFIRM_SCRIM = (15, 17, 22, 189)  # _INK_000 at .74, in QColor(*t) form

# Manage Data (§11.4.7).  Top to bottom is the dependency order: roots →
# catalogue → scan → probe → match → what match could not place → readout.
#: The root folders band (§11.5) — 2026-09-25.  **A root row is 26, under
#: HIT_MIN 44, and that is Ian's call**, the second time the floor is lowered
#: for one control (the first was HL_ROW_H, §4).  A row is one T_BODY line of
#: path — 13 × 1.4 = 18.2 — with SP_XS-ish above and below; at 44 the band
#: showed three roots on a window sized to a 900 display and Ian had six.
#: The row is still the whole content width across, so the target is 668 ×
#: 26, and it is a list row under a mouse, not a button under a thumb.
MANAGE_ROOT_ROW_H = 26
assert MANAGE_ROOT_ROW_H < HIT_MIN and MANAGE_ROOT_ROW_H >= T_BODY.px * T_BODY.leading + 2 * 3
#: The band is as tall as the list: never fewer than MANAGE_ROOT_ROWS rows
#: (the empty band's sentence needs one), never more than
#: MANAGE_ROOT_ROWS_MAX at the design height — 8 × 26 = 208 leaves the
#: readout six lines — plus one per MANAGE_ROOT_ROW_H the window is taller.
#: Only past that does the band scroll (the wheel, and *N above · N below*).
MANAGE_ROOT_ROWS = 3
MANAGE_ROOT_ROWS_MAX = 8
UNRES_BAND_H = SET_ROW_H + SP_XL   # 64 — the fifth band, §11.4.11.  Here and
                                   # not in §9 with MANAGE_H: this is a band
                                   # inside the window, and §9 is the shell.
TIDY_BAND_H = UNRES_BAND_H         # 64 — the sixth, §11.4.12.  The same row at
                                   # the same pitch: they are two doors to the
                                   # same stage's aftermath and a reader should
                                   # not have to ask whether they differ.
assert UNRES_BAND_H == 64 and TIDY_BAND_H == UNRES_BAND_H
STAGE_BTN_W = 148                  # three of them plus two SP_M inside the box
FETCH_BTN_W = 196                  # "Fetch Catalogue" is a longer label
READOUT_CAP = 2000                 # lines kept; oldest drop first.  Far past
                                   # what anyone reads, far short of what hurts

# ----------------------------------------------------------------------------
# 8.9 search — the suggestion dropdown, shared by both bars, and the Top 4
# picker's own field.  The panel invents nothing: it is a FlyoutMenu at
# MENU_ROW_H rows and MENU_CHAMFER corners, and it takes the width of whichever
# field it hangs from — so there is no SUGGEST_W here to disagree with SEARCH_W.
SUGGEST_MIN_CHARS = 1      # Ian asked for search to start on the FIRST
                           # letter (2026-12-08).  It used to be 2 because one
                           # letter matches most of a library; that is now
                           # fine, because the panel scrolls and the ladder
                           # still puts titles that START with the letter
                           # first.  Counted on the NORMALISED query, not the
                           # typed text, so "." alone still offers nothing
SUGGEST_WORD_MAX = 8       # words past this are dropped.  The search SQL grows
                           # three LIKE patterns per word, and dropping a tail
                           # can only ever WIDEN the result -- the safe
                           # direction for a panel that is thrown away on the
                           # next keystroke
SUGGEST_LIMIT = 8          # rows SHOWN at once.  8 · MENU_ROW_H + padding =
                           # 372, which clears Explore's band and still fits
                           # REF_H.  It is no longer a cap on how many titles
                           # come back: every match is in the panel, and the
                           # arrow keys (or the wheel) scroll past row 8
# The panel's own height, named once.  This sum was written out inline in the
# assert below AND a third time in ``FlyoutMenu.height_for`` — and §8.19 needs
# it to size a popup around the panel, which would have made four.  Naming it
# is the §16 rule applied to arithmetic rather than to a column.
SUGGEST_PANEL_H = 2 * MENU_PAD[1] + SUGGEST_LIMIT * MENU_ROW_H          # 372
assert SUGGEST_PANEL_H < REF_H - EXPLORE_AXIS_Y

# The Top 4 field sits ON the screen title's own line, which is SET_TITLE_H 18
# tall — a SHAPE_NAV hexagon is 56 and cannot go there (§11.2).  So it is a
# bare field with a glyph, and the header rule SP_SM below it is its underline.
SET_SEARCH_GLYPH = 12      # HEX_GLYPH's 18 overflows an 18 px line box
SET_SEARCH_GAP = SP_XL     # title → field, on the one line they share

# The four Top 4 titles under the triangles are painted LINES, not rows: they
# are not interactive, so SET_ROW_H's HIT_MIN floor does not apply — and four
# rows of 44 do not fit the window's minimum, where four of these do.  A line
# box plus SP_M of clearance, in the role a title is set in — T_BUTTON would
# print the film in a button's caps.
TOP4_LINE_H = round(T_TILE_TITLE.px * T_TILE_TITLE.leading) + SP_M    # 24
# 24 and not 25: Python rounds 12.5 to **12**, not 13 — banker's rounding, and the
# arithmetic done by hand here would have said 25.  §11.4.7 is where that mistake was
# made before.  Computed, then read back.

# Each of those four lines carries one control: a small outline hexagon just
# left of the year, shown while the line is hovered, that opens the slot menu
# (§11.2).  The drawn mark is 22 × 14 — HOME_GLYPH's sheet, notched at half its
# height the way HomeButton notches, because HEX_NOTCH's 20 is a 168 px pill's
# number.  The WIDGET is HIT_MIN square: §4's floor, and taller than the 24 px
# line it sits on, so it overlaps its neighbours — harmless, because only the
# hovered line's button is ever shown.
TOP4_SLOT_HEX = (22, 14)
TOP4_SLOT_HEX_NOTCH = TOP4_SLOT_HEX[1] / 2.0
TOP4_SLOT_GAP = SP_SM             # hexagon → year, and title → hexagon

# The slot menu is WIDER than MENU_W_SUB, and its longest label is the reason.
# `Replace screenshot` measures 183 px at T_BUTTON, against the 166 a 210 px
# panel leaves inside MENU_PAD — so it shipped as `REPLACE SCREENS…`, elided in
# a menu with 258 px of empty screen to its left.  The four Explore dropdowns
# keep MENU_W_SUB; this one is a different menu with different words in it, and
# borrowing a width from a panel that holds `DRAMA` was the mistake.
# 232 = 183 + 2 * MENU_PAD[0], rounded up to the §3 ladder's next even step, and
# still well inside the picker's 468 px content box.  smoke_test asserts that
# no row elides, at every rank, which is the check that was missing.
TOP4_SLOT_MENU_W = 232
assert TOP4_SLOT_MENU_W > MENU_W_SUB

# The Add screenshot window (§11.2) — Window 6.  One title, one status line,
# one field, a preview and three actions.  The height is the window's own
# arithmetic over a MEASURED field (the AccountNameField lesson), so only the
# width is fixed here.
ADD_STILL_W = 360

# 8.14 the still — §3, §5.  What a cut frame is, and how it sits in a triangle.
#
# **The one pure black in the app, and it is not a surface.**  SURFACE_DEEP
# #0F1116 is the darkest thing §2 has, and against a photograph it reads as the
# app's own ground showing through a hole.  What is wanted here is a LETTERBOX:
# the picture ends, and past its edge there is nothing.  Every film in the
# library already draws that colour across the top and bottom of a scope frame,
# so matching it is the one case where leaving the palette is the accurate
# choice rather than a lapse.  It has exactly one caller — ``stills.paint_still``
# — and a second would mean it is being used as a surface after all.
STILL_VOID = "#000000"

# Cut width cap.  A cap and never an upscale: ``scale='min(STILL_MAX_W,iw)'``
# leaves a 1080p source at 1,920 and only shrinks a 4K one.  The number is the
# zoom's arithmetic, not the triangle's — TOP4_TRI_BASE is 176, but a still is
# also shown in Window 7 at twice that on a 2x display, and STILL_ZOOM_MAX
# crops to an eighth.  §9.7's strip cuts at 608 for a zone that never zooms.
STILL_MAX_W = 2560

# **Zoom is bounded; pan is not.**  §5 settled that the mode is forgiving —
# the picture may be pushed clean off the triangle, and the triangle then goes
# STILL_VOID.  A double-click resets, which is what makes an unbounded pan
# recoverable rather than dangerous.  Zoom is bounded only because both ends
# stop meaning anything: below a quarter the picture is a stamp in a black
# triangle, and above eight it is one pixel per pixel of a 4K source.
# 1.0 is COVER FIT, not 1:1 — the scale at which the picture just fills the
# triangle's bounding box.  Below 1 is legal and sometimes wanted: a whole
# scope frame inside a near-square triangle is a real answer.
STILL_ZOOM_MIN = 0.25
STILL_ZOOM_MAX = 8.0
STILL_ZOOM_STEP = 1.1          # one wheel notch

# Window 7 — Reposition still (§5).  The triangle is drawn at twice Home's so
# a framing decision is made at a size worth deciding at, and the canvas is
# larger again so the picture's own edges are visible outside it: what you are
# panning is legible only if you can see where it ends.
REPOS_TRI_BASE = TOP4_TRI_BASE * 2                   # 352
REPOS_TRI_H = TOP4_TRI_H * 2                         # 340
REPOS_CANVAS_W = 640
REPOS_CANVAS_H = 460
REPOS_W = REPOS_CANVAS_W + 2 * SET_PAD               # 692
#: How far outside the triangle the picture is dimmed to.  Not a new colour —
#: the painter's opacity, so it works over any frame.
REPOS_DIM = 0.28
#: Arrow-key nudge, as a fraction of the triangle box.  Small enough to place a
#: face, large enough that holding an arrow crosses the frame.
REPOS_NUDGE = 0.01

assert REPOS_CANVAS_W > REPOS_TRI_BASE and REPOS_CANVAS_H > REPOS_TRI_H

# 8.10 highlight — the band's four zones.  ``LAYOUT.md`` §9.7.
#
# **The band does not grow.**  HIGHLIGHT_H stays 220 and CONTENT_W stays 1360,
# so §8.1's arithmetic is untouched and Home still keeps both rails open.  That
# was the constraint the composition was handed rather than one it chose, and
# it is why there are four zones and not three.
#
# Every number here is composed from the ladders above — no new colour, no new
# type role, no new shape — and the five asserts are the composition's whole
# proof.  They are here rather than in a comment because §8.5 already learned
# that lesson: RAIL_TRACK_H was wrong for a week because nothing added it up.

HL_PAD = SP_XL                                  # 20, all four sides
HL_INNER_W = CONTENT_W - 2 * HL_PAD             # 1320
HL_INNER_H = HIGHLIGHT_H - 2 * HL_PAD           # 180

# --- zone 1, the still strip -------------------------------------------------
HL_STILL_W = 304
HL_STILL_H = 171                # 16:9 at exactly 19× — 304/16 = 19, 19×9 = 171
HL_SEG_COUNT = 5
HL_SEG_W = 56
HL_SEG_GAP = SP_XS
HL_SEG_H = TILE_PROGRESS_W      # the tile's own progress mark, divided in five
assert HL_STILL_W * 9 == HL_STILL_H * 16
assert HL_STILL_H + SP_XS + HL_SEG_H == HL_INNER_H
assert HL_SEG_COUNT * HL_SEG_W + (HL_SEG_COUNT - 1) * HL_SEG_GAP == HL_STILL_W

# What the strip's frames are CUT at, as opposed to drawn at.  Derived from
# HL_STILL_W and not written as 608, so the zone's width and the cut width can
# never drift apart — §8.14's prose said "the strip cuts at 608" with no
# constant behind it, which is how a number becomes folklore.
#
# **Twice the zone, and never STILL_MAX_W.**  2,560 is the Top 4 zoom's number
# (§8.14): that still is shown in Window 7 at twice Home's size and cropped to
# an eighth, so it needs the pixels.  This zone never zooms and never crops —
# it is 304 wide, always — so 2x for a HiDPI display is the whole requirement.
HL_STILL_CUT_W = 2 * HL_STILL_W                            # 608
assert HL_STILL_CUT_W == 608

# Where in the running time the five are cut.  Both ends are thrown away on
# purpose: before 15 % is studio idents, a black hold and opening titles, and
# one film's logos look like another's; after 75 % is the third act, where a
# still is a spoiler shown to somebody who has not decided to watch yet.
HL_STRIP_MARKS = (0.15, 0.30, 0.45, 0.60, 0.75)
assert len(HL_STRIP_MARKS) == HL_SEG_COUNT

# **How many frames ffmpeg looks at before choosing one, and it is the whole
# runtime of this feature.**  A fixed timestamp lands on a fade or a black
# frame often enough to matter, so each cut takes the best frame in a window
# rather than the frame on the mark — ffmpeg's ``thumbnail=N``, which decodes
# N frames, scores them and writes the most representative.  Nothing to do
# with a tile thumbnail; the collision is ffmpeg's and it is unfortunate.
#
# 50 is ~2 seconds at 24 fps, and it was MEASURED rather than guessed: five
# cuts cost 12.1 s at 200, 4.6 s at 50 and 2.6 s with no search at all, so the
# search IS the bill and 200 was five times a plain cut.  It still steps off a
# hard black frame; what it cannot always escape is a long slow fade, which is
# one dim frame in five and a fair trade for four fifths of the time back.
#
# **The same number on every path.**  If a bulk pre-cut ever used a different
# window from the band's own, the 4K bubble's strip and the 1080p bubble's
# strip would be frames chosen by different rules from one film, with nothing
# on screen to explain it.  Changing it invalidates every cut strip — see
# ``stills.strip_recipe``.
HL_STRIP_SEARCH = 50

# JPEG quality for a strip frame — ffmpeg's ``-q:v``, where lower is better.
# 4 rather than the Top 4's 2 because this frame is 608 px and looked past,
# and that one is 2,560 px and zoomed into.  Measured at 17 KB a frame on a
# grainy 1080p source.
HL_STRIP_QUALITY = 4

# --- the four columns --------------------------------------------------------
# **Three of the four are fixed and the identity column is elastic**, since
# 2026-08-27 — the band is as wide as the rail it opens above, and the rail now
# follows the window.  Every number below is the REFERENCE case; a live panel
# asks ``highlight_zones(self.width())``.  Identity absorbs the slack because
# it is the only zone holding text that benefits from it: the still is a fixed
# 16:9 crop, a credit row is a name at 288, and the open zone is exactly one
# pill wide by construction.
HL_INFO_W = 500
HL_CREDIT_W = 288
HL_PICK_W = STARTOVER_PILL_W    # 176 — the open zone is exactly one pill wide,
                                # which is what lets a series put SEASON and
                                # EPISODE there without touching anything else
HL_GUTTER = SP_2XL
assert (HL_STILL_W + HL_GUTTER + HL_INFO_W + HL_GUTTER
        + HL_CREDIT_W + HL_PICK_W) == HL_INNER_W

HL_STILL_X = HL_PAD                                        # 20
HL_INFO_X = HL_STILL_X + HL_STILL_W + HL_GUTTER            # 350
HL_CREDIT_X = HL_INFO_X + HL_INFO_W + HL_GUTTER            # 876
HL_PICK_X = HL_CREDIT_X + HL_CREDIT_W                      # 1164
# True at the reference width, and ``highlight_zones`` is what keeps it true at
# every other one — credits and the open zone right-anchor to the panel's own
# edge, so this identity holds live rather than only at import.
assert HL_PICK_X + HL_PICK_W == CONTENT_W - HL_PAD

# --- zone 2, identity --------------------------------------------------------
# The three gaps GROW downward — SP_SM, SP_XL, SP_2XL — and that is the
# grouping.  Title to meta is tightest because they are the same fact said
# twice; meta to bubbles crosses from what the title *is* to what you *own*;
# bubbles to buttons crosses from fact to action.  No rule is drawn because the
# ladder has already said it.
HL_TITLE_H = round(T_DISPLAY.px * T_DISPLAY.leading)       # 42
HL_META_H = round(T_MICRO.px) + 2                          # 12
HL_BUBBLE_H = 22
HL_BUBBLE_NOTCH = 8        # HEX_NOTCH's 20 is a FILTER_W 168 pill's number and
                           # would swallow a 22 px shape whole — the same
                           # correction SET_SHEET_CHAMFER and HOME_GLYPH record
HL_BUBBLE_PAD = SP_XL      # inside a bubble, each end
HL_BUBBLE_GAP = SP_S
HL_META_Y = HL_TITLE_H + SP_SM                             # 52
HL_BUBBLE_Y = HL_META_Y + HL_META_H + SP_XL                # 84
HL_ACTION_Y = HL_BUBBLE_Y + HL_BUBBLE_H + SP_2XL           # 132
assert HL_ACTION_Y + SHAPE_ACTION == HL_INNER_H

# A bubble is painted at HL_BUBBLE_H and hit-tested at HIT_MIN, the way
# BackButton draws 10 × 14 and sizes itself to 44.  The box runs y 73 → 117,
# which clears the meta line's foot at 64 and the action row's head at 132 —
# and that clearance is *why* the bubble row sits at 84 rather than anywhere
# else.  Asserted, because moving any gap above silently eats it.
HL_BUBBLE_HIT_TOP = HL_BUBBLE_Y + HL_BUBBLE_H // 2 - HIT_MIN // 2
assert HL_BUBBLE_HIT_TOP >= HL_META_Y + HL_META_H
assert HL_BUBBLE_HIT_TOP + HIT_MIN <= HL_ACTION_Y

# --- zone 3, credits ---------------------------------------------------------
# **FIVE rows of 36, and 36 is under HIT_MIN 44 on purpose — see §4.**
# This block used to read "180 ÷ HIT_MIN is four rows, and the column's WIDTH
# has nothing to do with it", with `assert HL_ROW_H >= HIT_MIN` under it.  Ian
# asked for a director above four cast on 2026-08-25 and was shown what it
# costs; he took it.  The floor is HIS to lower and it is lowered HERE, once,
# for one control — not quietly widened for every control that finds 44
# inconvenient.  A credit row is a hit target (it opens the person popup) and
# the rows are adjacent, so the paint-small/hit-big trick MOD_BOX and the
# bubbles use cannot rescue it: enlarged boxes would overlap each other.
#
# The band cannot grow to pay for it — HIGHLIGHT_H 220 is pinned by "it already
# exists, just fit the ui design into what it is right now" (§9.7).
HL_ROW_H = 36
HL_ROWS = 5
assert HL_ROWS * HL_ROW_H == HL_INNER_H
# The row's INK is one line now, not a stack, and that is what makes 36 legible
# rather than merely arithmetic.  Name and role sat one above the other in 45 px
# — 18 + 3 + 12 = 33, with 5 px of air either side.  The same stack inside 36
# leaves 1.5, and a lit row fills its whole rect, so five near-touching rows
# turned the hover ground into one solid column with no gap between people.
# Side by side, the row is a single 18 px line with 9 px of air, the rows
# separate again, and the column reads as a name/role table.  The 288 px width
# is what pays for it, and it is the width the four-row version never used.
HL_ROW_PAD = (HL_ROW_H - round(T_BODY.px * T_BODY.leading)) // 2   # 9
assert HL_ROW_PAD == 9

# --- zone 4, the open end ----------------------------------------------------
# Empty on a film.  A series stacks SEASON over EPISODE here, bottom-aligned so
# the lower one sits exactly level with WATCH.
HL_PICK_GAP = SP_M
HL_PICK_Y = HL_INNER_H - (2 * SHAPE_ACTION + HL_PICK_GAP)  # 72
assert HL_PICK_Y + 2 * SHAPE_ACTION + HL_PICK_GAP == HL_INNER_H

EP_CELL = HIT_MIN          # an episode cell is HIT_MIN square in BOTH
EP_COLS = 5                # directions without trying — which a MENU_ROW_H list
                           # of 24 episodes (1056 px in a 900 px window) is not
EP_MENU_W = EP_COLS * EP_CELL + 2 * MENU_PAD[0]            # 264
assert EP_MENU_W == 264

# **Both picker flyouts are RIGHT-ALIGNED to the band's content edge and open
# downward from its top.**  Neither can hang below the control that opens it:
# the episode pill's own top is at HL_PAD + HL_PICK_Y + SHAPE_ACTION +
# HL_PICK_GAP = 152, and a five-row grid is 240, so a flyout dropped from there
# would be two thirds outside a 220 px band.  Opening at HL_PAD is the Modify
# mark's answer (§8.13) and it is the same answer here.
#
# Rightward is impossible rather than merely ugly: the open zone ENDS on the
# content edge (HL_PICK_X + HL_PICK_W == CONTENT_W - HL_PAD), so a panel whose
# left edge is the control's would run 264 px past the window.
EP_MENU_X = CONTENT_W - HL_PAD - EP_MENU_W                 # 1076
SEASON_MENU_W = MENU_W_SUB                                 # 210
SEASON_MENU_X = CONTENT_W - HL_PAD - SEASON_MENU_W         # 1130
assert EP_MENU_X + EP_MENU_W == SEASON_MENU_X + SEASON_MENU_W == CONTENT_W - HL_PAD
assert EP_MENU_X > HL_INFO_X          # neither may cover the title or the meta

# The room a flyout inside the band actually has.  Same number the Modify
# menu's four rows are measured against, and for the same reason: the panel is
# a child of the BAND, so Qt clips it at 220 whatever it thinks its height is.
# A long season therefore scrolls, exactly as the country and language lists
# already do (§9.4) — rows clipping at the bottom edge is the scroll cue.
PICK_MENU_MAX_H = HIGHLIGHT_H - HL_PAD                     # 200
assert 2 * MENU_PAD[1] + 4 * EP_CELL <= PICK_MENU_MAX_H    # four rows fit whole
assert 2 * MENU_PAD[1] + 5 * EP_CELL > PICK_MENU_MAX_H     # a fifth must scroll

# 8.11 the log entry — the ``Logged`` control in the highlight band's open
# zone, and the popup it raises.  ``LAYOUT.md`` §9.7; the Log PAGE §17 designs
# is a different surface and takes §8.12's ``LOG_*`` names.
#
# The control is one object: a ``panel()`` outline around the mark AND its
# label, so the word is inside the control rather than beside it.  That shape
# is §4's answer to a rectangle — the diamond's 45° cut into two opposite
# corners — and it is what the flyouts, this band and the popup are already
# drawn in, so the control needs no shape of its own.
LOGGED_H = SHAPE_ICON          # 44 — the outline's height, and HIT_MIN exactly
LOGGED_CHAMFER = SP_SM         # 10.  MENU_CHAMFER's 20 is a 248 px flyout's
                               # number and would eat a 44 px tall outline:
                               # the same correction SET_SHEET_CHAMFER 4 and
                               # HL_BUBBLE_NOTCH 8 each made at their own scale
LOGGED_PAD = SP_M              # 12 — inside the outline, each end
LOGGED_HEX = (22, 14)          # the mark: hollow for nothing logged, filled
                               # for an entry.  A §4 hexagon, so the one shape
                               # inside the one container is family, not icon
LOGGED_HEX_NOTCH = LOGGED_HEX[1] / 2.0   # ends at 45°, the way TOP4_SLOT_HEX
                               # notches — HEX_NOTCH's 20 is a 168 px pill's
LOGGED_GAP = SP_SM             # mark → label
LOGGED_Y = 0                   # the open zone's own top, level with the title

# The control takes the TOP of the open zone and the season/episode pair keeps
# the bottom (HL_PICK_Y 72), so the two never have to negotiate for the 176.
assert LOGGED_H + SP_2XL <= HL_PICK_Y
# Its width is measured from its label, so only the fixed part is checked here.
assert 2 * LOGGED_PAD + LOGGED_HEX[0] + LOGGED_GAP < HL_PICK_W

# The popup.  Both states are the SAME 520 x 256 and the two asserts below are
LOG_POPUP_W, LOG_POPUP_H = 520, 256
LOG_POPUP_PAD = SET_PAD                  # 26 — one padding, four surfaces now
LOG_POPUP_CONTENT_W = LOG_POPUP_W - 2 * LOG_POPUP_PAD          # 468
LOG_POPUP_HEAD_NEW = SET_TITLE_H         # 18 — a rail head's line box
LOG_POPUP_HEAD_VIEW = SHAPE_ICON         # 44 — the edit diamond sets the row
LOG_POPUP_FIELD_NEW = 100
LOG_POPUP_FIELD_VIEW = 74
LOG_POPUP_EDIT_GLYPH = 20                # inside the 44 diamond, as SETTINGS_GLYPH
assert (LOG_POPUP_PAD + LOG_POPUP_HEAD_NEW + SP_L + LOG_POPUP_FIELD_NEW
        + SP_XL + SHAPE_ACTION + LOG_POPUP_PAD) == LOG_POPUP_H
assert (LOG_POPUP_PAD + LOG_POPUP_HEAD_VIEW + SP_L + LOG_POPUP_FIELD_VIEW
        + SP_XL + SHAPE_ACTION + LOG_POPUP_PAD) == LOG_POPUP_H

# The action row: rating, enjoyment, one button.  Solved against the content
# width rather than measured, the way §8.4's three widths are.
LOG_POPUP_RATING_COUNT = 5
LOG_POPUP_RATING_MARK = 22               # painted; hit-tested at HIT_MIN, which
                                        # is FormatBubble's own arrangement
LOG_POPUP_RATING_GAP = SP_S
LOG_POPUP_RATING_W = (LOG_POPUP_RATING_COUNT * LOG_POPUP_RATING_MARK
                     + (LOG_POPUP_RATING_COUNT - 1) * LOG_POPUP_RATING_GAP)  # 142
LOG_POPUP_ENJOY_W = 156
LOG_POPUP_ENJOY_CELL = 52
LOG_POPUP_ENJOY_GLYPH = 22
LOG_POPUP_BTN_W = CONFIRM_BTN_W          # 120 — the confirm panel's button
assert LOG_POPUP_RATING_W == 142
assert 3 * LOG_POPUP_ENJOY_CELL == LOG_POPUP_ENJOY_W
assert LOG_POPUP_ENJOY_CELL >= HIT_MIN

# What is left over is the gap between the two values, and it stays wider than
# a band gap so they never read as one control.
LOG_POPUP_SLACK = (LOG_POPUP_CONTENT_W - LOG_POPUP_RATING_W - LOG_POPUP_ENJOY_W
                  - SP_M - LOG_POPUP_BTN_W)                  # 38
assert LOG_POPUP_SLACK >= SP_3XL

# ======================================================= §8.12 THE LOG PAGE
# ``LAYOUT.md`` §17.4–§17.9.  The ruled ledger, its entry band and its scrub
# spine.  §8.11 above is the *popup*; this is the *page*, and §9.7 records why
# the two surfaces are not one — ``LOG_POPUP_*`` there, ``LOG_*`` here.
#
# **Almost nothing here is a new number.**  The row is ``SET_ROW_H``, the head
# lane is ``EXPLORE_RAILS_Y``, the rule is ``EXPLORE_RULE_Y``, the filter line
# is ``EXPLORE_COUNT_Y``, the axis is ``EXPLORE_AXIS_Y``.  Two pages that print
# a rule on different lines would read as two apps.

LOG_ROW_H = SET_ROW_H                    # 44 — and it is HIT_MIN, so a ledger
assert LOG_ROW_H == HIT_MIN              #      row is its own hit target
LOG_QUIRE = 5                            # a rule every fifth ordinal, not per row

# The table, and the nine columns.  ``LOG_COLS`` is (x, w) per column in order;
# the widths must sum to ``LOG_TABLE_W`` in exactly ONE place or the head lane
# and the rows disagree by a pixel.  The assert is that one place.
#
# **GENRE went on 2026-08-24 and it took ``LOG_COL_GENRE`` with it** (§19.7).  A
# ledger column has room for one genre and a title has three, so the cell was
# filled with the alphabetically first — arbitrary, and the method that answered
# it (``Library.primary_genres``) had exactly this one caller and went with it.
# Its 120 px are split: 30 to KIND, which is what lets ``MANUAL`` stop
# overhanging, and 90 to WRITING, which is the only column that can spend them.
#
# **The assert below guards the WIDTHS and nothing else, and that is not
# sufficient** — see §19.7.  Three things in ``log_page.py`` know column
# *indices* as literal integers (``LedgerView.SORT_COLS``, the ``heads`` tuple,
# and ``_paint_row``'s direct ``cols[n]`` reads), and deleting a column
# renumbers every one of them after it.  A wrong index paints correctly and
# sorts by the wrong key, silently, with this assert still green.  The next
# column change has to edit all three by hand.
LOG_TABLE_X = SP_PAGE                    # 40
LOG_TABLE_W = 1232
LOG_COL_NO, LOG_COL_WASH, LOG_COL_TITLE = 56, 40, 382
# KIND is 76 and not 68.  68 fits ``MANUAL`` (63.5 at ``T_MICRO``) with 4.5 px
# to spare and buys WRITING eight more — and 4.5 px is not a gutter: every other
# cell on this page reserves ``SP_M`` 12, and ``_paint_rating`` starts at its
# cell's x with no left pad, so RATING's first diamond would sit half a
# character from the ``L``.  The assert passes on both, which is why the choice
# is written down here rather than left to the arithmetic.
LOG_COL_YEAR, LOG_COL_KIND = 44, 76
LOG_COL_RATING, LOG_COL_ENJOY = 84, 52
LOG_COL_SEEN, LOG_COL_WRITING = 56, 442
_LOG_W = (LOG_COL_NO, LOG_COL_WASH, LOG_COL_TITLE, LOG_COL_YEAR, LOG_COL_KIND,
          LOG_COL_RATING, LOG_COL_ENJOY, LOG_COL_SEEN, LOG_COL_WRITING)
assert sum(_LOG_W) == LOG_TABLE_W
assert len(_LOG_W) == 9

def log_table_w(page_w: int) -> int:
    """The ledger's width on a Log page ``page_w`` wide — §8.12 follows the
    frame the way §8.5's rails do.  Everything the window gains past ``REF_W``
    goes into the table, so its right edge keeps the artboard's distance from
    the scrub spine at every width.  The page can never be narrower than
    ``REF_W`` (its minimum size), so the clamp is for a widget measured before
    its first layout, not a narrow form."""
    return LOG_TABLE_W + max(0, int(page_w) - REF_W)


def log_cols(table_w: int = LOG_TABLE_W):
    """(x, w) per column for a ledger ``table_w`` wide, accumulated once so no
    caller adds them up again.

    **TITLE and WRITING take the slack, half each** (WRITING the odd pixel) —
    the two cells that elide.  Every other column is solved against what it
    holds (a four-digit year, ``MANUAL``, a run of five diamonds), so widening
    it would only move empty space around.  ``log_cols(LOG_TABLE_W)`` is
    ``LOG_COLS`` exactly, which is what keeps this a no-op at 1440."""
    slack = max(0, int(table_w) - LOG_TABLE_W)
    widths = list(_LOG_W)
    widths[2] += slack // 2
    widths[8] += slack - slack // 2
    out, x = [], LOG_TABLE_X
    for w in widths:
        out.append((x, w))
        x += w
    return tuple(out)

LOG_COLS = log_cols(LOG_TABLE_W)
assert LOG_COLS[0][0] == LOG_TABLE_X
assert log_table_w(REF_W) == LOG_TABLE_W
assert all(c[0] + c[1] == n[0] for c, n in
           zip(log_cols(LOG_TABLE_W + 1281), log_cols(LOG_TABLE_W + 1281)[1:]))
assert log_cols(LOG_TABLE_W + 1281)[-1][0] + log_cols(LOG_TABLE_W + 1281)[-1][1] \
    == LOG_TABLE_X + LOG_TABLE_W + 1281
assert LOG_COLS[-1][0] + LOG_COLS[-1][1] == LOG_TABLE_X + LOG_TABLE_W   # 1272
assert LOG_COLS[-1][0] + LOG_COLS[-1][1] + SP_3XL <= REF_W - HOME_SCRIM + 34

# The y ladder, and it is Explore's.  ``LOG_BODY_Y`` **is** ``EXPLORE_RAILS_Y``
# and the head above it sits a rail head's own arithmetic higher.
LOG_HEAD_Y = EXPLORE_RAILS_Y - RAIL_HEAD_H - RAIL_HEAD_GAP     # 150
LOG_BODY_Y = EXPLORE_RAILS_Y                                   # 178
assert LOG_HEAD_Y == 150

# The ledger clips at the frame; the cut row is the scroll cue (§9.11's rule).
LOG_ROWS_VISIBLE = (REF_H - LOG_BODY_Y - RULE_W) // LOG_ROW_H   # 16
LOG_ROWS_FULL = (REF_H - SP_PAGE - LOG_BODY_Y - RULE_W) // LOG_ROW_H
assert LOG_ROWS_FULL == 15

# The slack the scroll range carries past the last row.  The clipped row
# **mid**-scroll is the cue and is untouched; this exists because at the very
# bottom the last row's own edge was the widget's edge, so the rule closing
# the table — drawn at ``y + LOG_ROW_H`` — fell one pixel outside it and never
# drew at all.  ``SP_PAGE``, because it is the margin every other page ends on.
LOG_LEDGER_TAIL_H = SP_PAGE                                    # 40

# The wash chip.  Eight hues exist, so there are eight possible chips — see
# ``WASH_MOTIF_MIN`` in §6 for why they are cacheable.
LOG_CHIP = 28
LOG_CHIP_INSET = (LOG_COL_WASH - LOG_CHIP) // 2                # 6
LOG_STAR = (10, 14)                      # mark, pitch — the row's rating run
LOG_STAR_RUN = 4 * LOG_STAR[1] + LOG_STAR[0]                   # 66
assert LOG_STAR_RUN <= LOG_COL_RATING
LOG_NOD_ROW = 16                         # ``g`` for _nod() at row scale
LOG_SEEN_GLYPH = 12                      # the rewind mark, drawn at 2 or more
LOG_UNRATED_DASH = 12                    # absence, not an empty run

# The entry band.  Both heights are whole numbers of rows, which is what keeps
# every row and every quire rule below the band on the grid.
LOG_BAND_H = 6 * LOG_ROW_H                                     # 264
LOG_BAND_OPEN_H = 9 * LOG_ROW_H                                # 396
LOG_BAND_NEW_H = 8 * LOG_ROW_H                                 # 352
assert LOG_BAND_H % LOG_ROW_H == 0 and LOG_BAND_OPEN_H % LOG_ROW_H == 0
assert LOG_BAND_NEW_H % LOG_ROW_H == 0
LOG_BAND_PAD = (SET_PAD, SP_L)           # 26 across, 18 down
LOG_BAND_SLOT = 5                        # the viewport slot a press scrolls to

# Three lanes, one grammar, learned once — five offsets shared by all three so
# the chevrons line up in two columns.  ``RESUME_STACK``'s precedent.
LOG_LANE_PITCH = 80
LOG_LANE_X = (66, 122, 296, 386, 430)    # chevron · mark · readout · · chevron
LOG_MARK_SLOT = LOG_LANE_X[2] - LOG_LANE_X[1] - SP_M           # 162
LOG_RATING_MARK = 26                     # EntryRating's ``mark`` at band scale
LOG_RATING_PITCH = LOG_RATING_MARK + SP_S                      # 34
assert 4 * LOG_RATING_PITCH + LOG_RATING_MARK == LOG_MARK_SLOT
assert LOG_LANE_X[4] + SHAPE_ICON == 474

# The prose column — **the one width solved against what it holds** rather than
# against what was left over.  T_BODY 13 across 546 is ~70 characters, inside
# the 45–75 measure a page whose third job is "browse what I have written"
# cannot set outside.
LOG_NOTE_X = 498
LOG_NOTE_W = 546
# The midpoint of the marks column's right edge and the prose column's left,
# so it is derived rather than placed.  §17.6 said 464 and that was wrong: the
# last chevron *starts* at 430 and is 44 wide, so it ends at 474 and a rule at
# 464 runs through it.  The assert is what found it.
LOG_DIVIDER_X = (LOG_LANE_X[4] + SHAPE_ICON + LOG_NOTE_X) // 2  # 486
assert LOG_LANE_X[4] + SHAPE_ICON < LOG_DIVIDER_X < LOG_NOTE_X

# What is left of the band after the marks, the rule and the measured prose.
# ``RAIL_TRACK_W_REF``'s kind of derivation, not a chosen number.
LOG_BAND_INNER_R = LOG_TABLE_X + LOG_TABLE_W - LOG_BAND_PAD[0]  # 1246
LOG_WASH_X = LOG_NOTE_X + LOG_NOTE_W + SP_3XL                   # 1078
LOG_WASH_D = LOG_BAND_INNER_R - LOG_WASH_X                      # 168
assert LOG_WASH_D == 168
# §17.6 said 188, having taken the interior's right edge as 1266.  It is 1246
# — the band is 1232 wide from x40, so it ends at 1272 and the pad takes 26.
# Twenty pixels, caught here rather than on screen.

# The scrub spine.  The axis is the Home diamond's own centre — **not free**:
# if the Home button moves this must be recomputed from it, exactly as
# ``EXPLORE_CENTER_X`` is recomputed from its neighbours.
LOG_SPINE_AXIS = REF_W - SP_PAGE - SHAPE_ENTRY // 2            # 1370
LOG_SPINE_HIT = HIT_MIN
LOG_SPINE_TOP = LOG_BODY_Y + RULE_W + LOG_ROW_H                # 223
# The **reference-height instance** of a derived number, not a fixed edge:
# ``LogPage.resizeEvent`` recomputes it from ``self.height()``, so the spine
# grows with a window taller than ``REF_H`` the way the Home button beside it
# always has.  ``HOME_RAILS_BOTTOM``'s precedent.  It was a constant, and on a
# maximised window the bar therefore stopped three hundred pixels short of the
# list it indexes.  Everything below that reads it is the ``REF_H`` case.
LOG_SPINE_BOTTOM = REF_H - SP_PAGE - SHAPE_ENTRY - SP_ML       # 786
LOG_SPINE_TRACK = LOG_SPINE_BOTTOM - LOG_SPINE_TOP
LOG_SPINE_TICK = 10
LOG_SPINE_HISTORY_DX = SP_L                                    # 18, left of the axis
# The scrub track stops this far short of the spine widget's own top and
# bottom.  The marker and the anchor labels are centred ON the track and a
# widget clips its own painting, so at fraction 0 and fraction 1 both were cut
# in half by the edge.  Half a row, which is what a ``T_MICRO`` label in its
# ``LOG_ROW_H`` box needs; the marker triangle needs only half of
# ``RAIL_BULLET``'s height, and the assert is what keeps the larger of the two.
LOG_SPINE_END_INSET = LOG_ROW_H // 2                           # 22
assert LOG_SPINE_END_INSET >= RAIL_BULLET[1] / 2.0
LOG_ANCHOR_W = 54
LOG_ANCHOR_GAP = HIT_MIN                 # geometric, so data cannot break HIT_MIN
LOG_ANCHORS_MAX = 8                      # the five SEMANTIC sorts only; the
                                         # ordinal sort is capped by the gap
# One anchor every 500 ordinals, **fixed rather than fitted to the log's
# size**: the ladder this replaced chose the step from the entry count, so the
# spine's ruler changed under a user who had already learned it.  Under 500
# entries there is no anchor and the marker is the whole story; past about
# 6,400 the ``LOG_ANCHOR_GAP`` rule thins them by dropping every other one,
# which reads as every 1,000 — not as the lower half of the gutter going
# blank, which is what the count cap did.
LOG_ORDINAL_STEP = 500
LOG_SCRUB_READOUT = (264, 60)            # 264 because it names a TITLE
assert LOG_SPINE_BOTTOM < REF_H - SP_PAGE - SHAPE_ENTRY + SP_ML
assert LOG_SPINE_AXIS == 1370


def log_spine_axis(page_w: int) -> int:
    """``LOG_SPINE_AXIS`` for a page ``page_w`` wide — still the Home
    diamond's centre, and the Home diamond is right-anchored."""
    return int(page_w) - SP_PAGE - SHAPE_ENTRY // 2

assert log_spine_axis(REF_W) == LOG_SPINE_AXIS

# The header.  Three hexagons on one rhythm — §8.6's derivation for FILTER_W
# and HIDE_W, then rounded up.  ``LOG_REWATCH_W`` is struck: Rewatched went
# back into the Filter flyout, where it was always a dimension (§16.9).
LOG_NEW_W = 176
LOG_SORT_W = HIDE_W                      # 152 — Sort carries no glyph, so its
                                         # content is a label alone
LOG_MENU_W_SORT = MENU_W_FILTER          # 210
LOG_MENU_W_FILTER = MENU_W_FILTER

# The writing toggle — a PENTAGON, and the one shape outside §4's four.  Added
# on the user's request 2026-08-24 and recorded rather than absorbed: it is the
# app's only control that stays pressed, so a shape nothing else uses marks a
# behaviour nothing else has.  A second pentagon anywhere is a regression.
LOG_TOGGLE = 26
LOG_TOGGLE_HIT = HIT_MIN
LOG_TOGGLE_SHEET = (14, 18)              # the glyph: §4's own ``panel``, upright
LOG_TOGGLE_CHAMFER = 5                   # panel()'s cut at a 14 px scale
LOG_SEARCH_X = REF_W - SP_PAGE - SEARCH_W                       # 1060
# ``LOG_TOGGLE_X`` and ``LOG_SEARCH_DIVIDER_X`` below are only ever read
# relative to ``LOG_SEARCH_X``, so the bar's insides need no width of their
# own: the page moves the whole bar to ``log_search_x(self.width())``.
def log_search_x(page_w: int) -> int:
    return int(page_w) - SP_PAGE - SEARCH_W

assert log_search_x(REF_W) == LOG_SEARCH_X
LOG_TOGGLE_X = LOG_SEARCH_X + SEARCH_W - HEX_PAD_H - LOG_TOGGLE_HIT + 11
LOG_SEARCH_DIVIDER_X = LOG_TOGGLE_X - SP_L
assert LOG_TOGGLE_X + LOG_TOGGLE_HIT <= LOG_SEARCH_X + SEARCH_W

# The create band's title line.
LOG_TITLE_FIELD_W = 420                  # the suggestion panel hangs at this width
LOG_YEAR_FIELD_W = 100
LOG_MANUAL_TAG = (96, 26)
LOG_TITLE_ROW_H = SHAPE_ICON             # the line the title and year sit on
assert LOG_BAND_NEW_H >= (LOG_BAND_PAD[1] + LOG_TITLE_ROW_H + SP_L
                          + 3 * LOG_LANE_PITCH + LOG_BAND_PAD[1])


# 8.13 the Modify mark — the highlight band's sixth control, its menu, and the
# popup behind More…  ``LAYOUT.md`` §9.7.  §8.12 stays reserved for the Log
# page's ``LOG_*`` (§17.4); nothing here may take one of those names.
#
# **The mark is in the identity column and not the open zone, and the reason is
# ownership rather than space.**  There was room beside ``Logged`` — 176 less
# its ~112 — and the first draft took it.  But ``log_entry`` is keyed by
# ``account_id`` and ``tag_claim`` is not: putting a household-wide control
# next to a per-account one says the two are siblings, and on a second profile
# that reads as a personal preference while quietly editing what everyone sees.
# So the mark sits with the library's own claims, at the end of the title's
# row, and the open zone stays what is *yours*.
MOD_MARK = MARK_SIZE       # 14 — the flyouts' indicator, reused deliberately:
                           # a diamond that opens a menu of marks is the
                           # vocabulary drawing itself, not a seventh glyph
MOD_BOX = HIT_MIN          # painted 14, hit-tested 44 — BackButton's rule
MOD_CHAMFER = LOGGED_CHAMFER   # 10, and for LOGGED_CHAMFER's own reason: this
                           # outline is 44 tall and MENU_CHAMFER's 20 would
                           # eat it.  Drawn on hover ONLY, so the resting state
                           # is a hairline mark and nothing else
MOD_GAP = SP_M             # title → mark

# What the mark costs, and it is the only number in the band that moves: the
# app's most generous title elides at 444 rather than 500.  Still wider than
# the resume hero's 398 (§8.4), and nothing is repositioned — the box takes
# height the identity column was not using.
HL_TITLE_W = HL_INFO_W - MOD_GAP - MOD_BOX                 # 444
MOD_X = HL_INFO_X + HL_INFO_W - MOD_BOX                    # 806
assert HL_TITLE_W + MOD_GAP + MOD_BOX == HL_INFO_W
assert HL_TITLE_W > RESUME_TEXT_W
# It clears the bubbles without arithmetic: the mark's box ends at HIT_MIN 44
# and their hit rectangle does not start until HL_BUBBLE_HIT_TOP 73.  Asserted,
# because closing the title-to-meta gap would silently overlap two hit targets
# whose x ranges happen not to meet today.
assert MOD_BOX <= HL_BUBBLE_HIT_TOP

# The menu.  **Four rows is the ceiling and the band is what sets it**: a fifth
# would be clipped by the row that owns the panel, since the flyout is a child
# of the band (§9.7 — no page may be told the band exists).  That cap is also
# why the mark had to go on the band's TOP row: 196 only fits starting at
# HL_PAD, so the menu's top edge and the mark's top edge are the same number
# and there is no clamping rule to get wrong.
MOD_MENU_W = MENU_W_FILTER     # 210 — Filter's width; this is Hide's twin and
                               # borrows the family's narrower panel
# --- the mark's three hexes, and the short menu they open — §9.7, 2026-08-25
# The mark was a 14 px diamond and the menu it opened was the claims list.
# Ian: "replace the overwrite button on the highlight with a simple 3 dots
# (hexes) that will open a kind of more options popup".  So the mark opens a
# MENU OF ACTIONS now, and the claims list is one row down it.
#
# **Three hexes and not three circles**, because this app has no circles except
# the tile chip and every other mark in it is straight-edged; and not three
# diamonds, because the diamond is the app's word for *marked* (§6) and a
# control that no longer opens a menu of marks must stop wearing it.
MOD_HEX_W = 8              # each hex, painted; the row of three is the glyph
MOD_HEX_H = 6
MOD_HEX_GAP = 4
MOD_DOTS_W = 3 * MOD_HEX_W + 2 * MOD_HEX_GAP               # 32
assert MOD_DOTS_W < MOD_BOX          # it is a mark inside the box, not the box
# The short menu: two rows today and room for four, which is the ceiling the
# band's own height sets and the reason the claims list could not simply grow.
MOD_MORE_W = MOD_MENU_W
# Three since §24: Overwrite · Multi play · Use as tile picture.  The ONE row
# left under MOD_MORE_MAX_ROWS is §9.7d's *Swap crop labels*, which is only
# there on a title with cropped and uncropped episodes — so the menu is full,
# and the next action needs a surface rather than a row.
MOD_MORE_ROWS = 3
MOD_MORE_MAX_ROWS = 4
_MOD_MORE_H = 2 * MENU_PAD[1] + MOD_MORE_MAX_ROWS * MENU_ROW_H
assert _MOD_MORE_H <= HIGHLIGHT_H - HL_PAD

MOD_MENU_ROWS = 4              # Adult · two learned · More…
MOD_MENU_X = MOD_X - SP_M - MOD_MENU_W                     # 584
assert MOD_MENU_X > HL_INFO_X - HL_GUTTER
# It opens to the LEFT because a flyout that covers its own control is the one
# thing the header flyouts never do.
assert MOD_MENU_X + MOD_MENU_W < MOD_X
_MOD_MENU_H = 2 * MENU_PAD[1] + MOD_MENU_ROWS * MENU_ROW_H  # 196
assert _MOD_MENU_H <= HIGHLIGHT_H - HL_PAD
assert 2 * MENU_PAD[1] + (MOD_MENU_ROWS + 1) * MENU_ROW_H > HIGHLIGHT_H - HL_PAD


# --- the band at a width that is not the reference — §8.10, 2026-08-27 -------
class HighlightZones(NamedTuple):
    """Where the band's four columns land in a panel ``width`` px wide."""

    info_w: int             # zone 2, the elastic one
    title_w: int            # …minus the Modify mark's box
    modify_x: int           # the mark, at the identity column's right end
    modify_menu_x: int      # its flyout, which opens leftward from the mark
    credit_x: int           # zone 3, right-anchored
    pick_x: int             # zone 4, right-anchored
    season_menu_x: int      # both picker flyouts right-anchor to the panel edge
    episode_menu_x: int


def highlight_zones(width: int) -> HighlightZones:
    """The band's columns for a panel of ``width`` — the elastic form of §8.10.

    The still stays at ``HL_STILL_X`` and identity still starts at
    ``HL_INFO_X``; credits, the open zone and the two picker flyouts anchor to
    the panel's RIGHT edge; identity is whatever is between them.  At
    ``CONTENT_W`` every field equals the module constant it generalises, which
    the assert below pins.

    The two flyouts are in here and not left at their tokens for a reason worth
    keeping: they are right-anchored *because* the open zone ends on the
    content edge (see ``EP_MENU_X``), so a panel whose left edge is the
    control's would run off the window.  Freeze them at 1076 and 1130 in an
    1840-wide band and they detach from the SEASON and EPISODE pills they
    belong to and open over the credits column instead.

    ``info_w`` floors at its reference 500: a panel narrower than the artboard
    cannot happen while ``MAIN_MIN_W`` is ``REF_W``, and if that ever changes
    this returns a readable band rather than a negative one.
    """
    width = int(width)
    inner_w = width - 2 * HL_PAD
    info_w = max(HL_INFO_W, inner_w - HL_STILL_W - 2 * HL_GUTTER
                 - HL_CREDIT_W - HL_PICK_W)
    pick_x = width - HL_PAD - HL_PICK_W
    modify_x = HL_INFO_X + info_w - MOD_BOX
    return HighlightZones(
        info_w=info_w,
        title_w=info_w - MOD_GAP - MOD_BOX,
        modify_x=modify_x,
        modify_menu_x=modify_x - SP_M - MOD_MENU_W,
        credit_x=pick_x - HL_CREDIT_W,
        pick_x=pick_x,
        season_menu_x=width - HL_PAD - SEASON_MENU_W,
        episode_menu_x=width - HL_PAD - EP_MENU_W,
    )


assert highlight_zones(CONTENT_W) == (HL_INFO_W, HL_TITLE_W, MOD_X, MOD_MENU_X,
                                      HL_CREDIT_X, HL_PICK_X, SEASON_MENU_X,
                                      EP_MENU_X)

# The popup.  Same 520 and the same 26 as the log entry's, because it is the
# same kind of surface over the same window — a second modal width would be a
# second answer to a question §8.11 already settled.
MOD_POPUP_W = LOG_POPUP_W                # 520
MOD_POPUP_PAD = LOG_POPUP_PAD            # 26
MOD_POPUP_CONTENT_W = MOD_POPUP_W - 2 * MOD_POPUP_PAD      # 468
MOD_POPUP_HEAD = SHAPE_ICON              # 44 — the title and its claim count
MOD_POPUP_FIELD = SHAPE_ICON             # 44 — type to filter, or to create
MOD_POPUP_ROWS = 4
MOD_POPUP_LIST_H = MOD_POPUP_ROWS * MENU_ROW_H             # 176
MOD_POPUP_BTN_W = LOG_POPUP_BTN_W        # 120
MOD_POPUP_H = (MOD_POPUP_PAD + MOD_POPUP_HEAD + SP_L + MOD_POPUP_FIELD
               + SP_M + MOD_POPUP_LIST_H + SP_XL + SHAPE_ACTION
               + MOD_POPUP_PAD)                            # 414
assert MOD_POPUP_H == 414
assert MOD_POPUP_ROWS * MENU_ROW_H == MOD_POPUP_LIST_H

# 8.19 the rail popups — what the two head actions raise.  ``LAYOUT.md`` §9.12.
# **8.19 since 2026-09-05; it was a second 8.14** — the still block above
# already carried that number, and the register (§16) says a number cannot be
# shared.  The still keeps 8.14, because §16.6's file map, Window 7 and the
# picker's own heading all cite it that way; this block was the newcomer.
# §8.12 stays reserved for the Log page's ``LOG_*`` (§17.4) and §8.13 is the
# Modify mark's; nothing here may take one of those names.
#
# Both are modal surfaces over MainWindow, the way LOG_POPUP_* and MOD_POPUP_*
# are, and both take SET_PAD — one padding, five surfaces now.

# --- See all ----------------------------------------------------------------
SEEALL_PAD = SET_PAD                                  # 26
# **Seven, and it is TILE_VISIBLE rather than a number chosen to fill a
# window.**  It was seven because that is what a rail row showed before it
# clipped, so the popup read as the rail unrolled.  Since 2026-08-27 a rail
# shows ``rail_metrics(row_width)[1]`` — nine on a 1920 window — and this does
# NOT follow it: the popup is a fixed modal that has to fit inside CONTENT_W
# (asserted below), and a grid that grew with the frame would be a different
# surface arguing a different case.  TILE_VISIBLE is now this popup's own
# reference, not a live link.
SEEALL_COLS = TILE_VISIBLE                            # 7
SEEALL_GRID_W = SEEALL_COLS * TILE_PITCH - SP_ML      # 1134
SEEALL_W = SEEALL_GRID_W + 2 * SEEALL_PAD             # 1186
SEEALL_ROW_PITCH = RAIL_TRACK_H + SP_XL               # 138
SEEALL_ROWS = 4                                       # FULL rows
# The cut fifth row, and the whole scroll cue.  It is the eighth tile's
# argument turned ninety degrees: the viewport is deliberately NOT a whole
# number of rows, so a fifth row shows its thumbnail cut in half and nothing
# else.  HIT_MIN 44 against TILE_THUMB_H 84 puts the cut MID-PICTURE and never
# mid-caption — a clipped picture reads as a cue, clipped text reads as the bug
# this project shipped once when RAIL_TRACK_H was 108.
SEEALL_PEEK = HIT_MIN                                 # 44
SEEALL_VIEW_H = SEEALL_ROWS * SEEALL_ROW_PITCH + SEEALL_PEEK           # 596
SEEALL_H = (2 * SEEALL_PAD + RAIL_HEAD_H + RAIL_HEAD_GAP
            + SEEALL_VIEW_H)                                           # 676
assert SEEALL_GRID_W == 1134 and SEEALL_W == 1186
assert SEEALL_VIEW_H == 596 and SEEALL_H == 676
assert SEEALL_W < CONTENT_W and SEEALL_H < CONTENT_H
# If this ever divides evenly there is no cut row, and therefore no cue that
# the grid scrolls at all.
assert SEEALL_VIEW_H % SEEALL_ROW_PITCH != 0
assert SEEALL_PEEK < TILE_THUMB_H

# --- The spin (§9.12) — a light that runs down the grid, slows, and lands ---
#
# **Its pace is budgeted, not fixed.**  The light visits every tile on its way
# down (that is what makes it read as a roll and not a jump), so a fixed step
# makes a long watchlist take seconds before it even starts to slow.  The cruise
# is therefore SWEEP_MS split across however many moves it has, held between a
# 60 Hz frame (faster would skip tiles on screen — the eye sees a jump) and
# FAST_MS (slower stops reading as fast).  Only the last EASE_MOVES slow down,
# quadratically, to SLOW_MS — the pause before the one it lands on.
SEEALL_SPIN_D = 26               # the die diamond as drawn; it is hit at HIT_MIN
SEEALL_SPIN_PIP = 4              # one pip — itself a diamond, §4's family
SEEALL_SPIN_PIP_STEP = 6         # pip centre to pip centre, across the diamond
SEEALL_SPIN_FAST_MS = 35         # the cruise's ceiling
SEEALL_SPIN_FLOOR_MS = 16        # the cruise's floor — one 60 Hz frame
SEEALL_SPIN_SWEEP_MS = 2400      # what the whole cruise may cost
SEEALL_SPIN_SLOW_MS = 360        # the last pause, before it lands
SEEALL_SPIN_EASE_MOVES = 12      # moves spent slowing down
SEEALL_SPIN_MIN_MOVES = 22       # a short list laps until it has run this far
assert SEEALL_SPIN_FLOOR_MS <= SEEALL_SPIN_FAST_MS < SEEALL_SPIN_SLOW_MS
assert SEEALL_SPIN_MIN_MOVES > SEEALL_SPIN_EASE_MOVES
# Three pips and their step must sit inside the diamond's own waist.
assert SEEALL_SPIN_PIP_STEP + SEEALL_SPIN_PIP < SEEALL_SPIN_D / 2 - BORDER_W
assert SEEALL_SPIN_D < HIT_MIN

# --- The person popup — §9.11 --------------------------------------------
#
# **The same surface, and therefore the same numbers.**  What the credits
# column's rows open is a grid of the titles one person worked on, which is
# structurally *See all* with a different head — so it reuses `TileGrid`, the
# panel, the pad and the seven-across derivation rather than deriving a second
# set that would drift from them.
#
# The names exist even though every value is an alias, because §16 is about one
# name per thing and `SEEALL_W` on a person's popup is a name lying about its
# subject.  The aliases are what make a later divergence a one-line change
# here instead of a search through two files.
#
# **It is a POPUP and not a page**, which is a reversal of §9.11's original
# plan (a `PersonPage` at stack index 3, made of rails).  Ian settled it on
# 2026-08-24.  A page would have needed a stack slot, a back path, its own
# empty state, and a highlight band inside it that could open a *second* person
# — a loop the popup simply cannot form, because a popup over a band is already
# as deep as this goes.
PERSON_PAD = SEEALL_PAD                               # 26
PERSON_COLS = SEEALL_COLS                             # 7
PERSON_GRID_W = SEEALL_GRID_W                         # 1134
PERSON_W = SEEALL_W                                   # 1186
PERSON_ROW_PITCH = SEEALL_ROW_PITCH                   # 138
# **Three full rows, not four.**  A person with more than 21 owned titles is
# rare where a watchlist with more than 21 is ordinary, and the shorter panel
# keeps the head — which is a NAME, the thing you opened this for — nearer the
# middle of the screen instead of at the top of a mostly empty grid.
PERSON_ROWS = 3
PERSON_PEEK = SEEALL_PEEK                             # 44
PERSON_VIEW_H = PERSON_ROWS * PERSON_ROW_PITCH + PERSON_PEEK           # 458
# The head carries the name AND the roles under it, so it is two lines where
# See all's is one.
PERSON_HEAD_H = RAIL_HEAD_H + T_MICRO.px + SP_XS
PERSON_H = (2 * PERSON_PAD + PERSON_HEAD_H + RAIL_HEAD_GAP
            + PERSON_VIEW_H)
assert PERSON_VIEW_H == 458
assert PERSON_W < CONTENT_W and PERSON_H < SEEALL_H
# The cut row is the only cue that the grid scrolls, here as there.
assert PERSON_VIEW_H % PERSON_ROW_PITCH != 0

# --- Add to watchlist -------------------------------------------------------
# The popup is a BAR and the suggestion panel hangs off it, rather than the bar
# being a 499-tall surface with the panel inside.  Two things settled that: a
# FlyoutMenu fills SURFACE_CONTROL and so does a modal panel, so a nested panel
# would have been the same fill on the same fill separated by a hairline; and
# 372 px of the surface would have been empty every time it opened.  Hung
# below, it behaves exactly as it does under Explore's bar and the Top 4 field.
ADD_PAD = SET_PAD                                     # 26
ADD_W = LOG_POPUP_W                                   # 520 — one modal width
ADD_CONTENT_W = ADD_W - 2 * ADD_PAD                   # 468
ADD_BAR_H = (2 * ADD_PAD + RAIL_HEAD_H + SP_L
             + SET_TITLE_H + SP_SM + RULE_W)          # 117
# The bar's y is fixed so that BAR + gap + PANEL centres as a group, which is
# what keeps the field from moving under the cursor when the panel opens — the
# property §8.11's two states protect one level down.
ADD_GROUP_H = ADD_BAR_H + SP_SM + SUGGEST_PANEL_H     # 499
assert ADD_CONTENT_W == LOG_POPUP_CONTENT_W
assert ADD_BAR_H == 117 and ADD_GROUP_H == 499
assert ADD_GROUP_H < REF_H - 2 * SP_PAGE

# 8.15 the player — §18's one page of chrome over one rectangle of video.
# **8.15 and not the 8.13 §18.8 first assigned**, because the Modify mark took
# 8.13 in the source before the player was built and the register (§16) says
# the number cannot be shared; §13's open row on the double claim closes this
# way.  Behaviour constants — idle timeout, seek size, volume range, the speed
# steps — live in ``player_page.py``, NOT here: §1–§8 are pixels at the
# artboard, and a seek size is not a pixel.

# The two scrims the chrome rides on: SURFACE_DEEP fading to nothing, down
# from the top edge and up from the bottom.  HOME_SCRIM 132 is a radial patch
# under one button and is not these.
PLAYER_SCRIM_T = 160
PLAYER_SCRIM_B = 240
# SURFACE_DEEP's first appearance at an alpha anywhere in the system — §2
# holds exactly two alphas and both are the grey tint, so this one is its own
# deliberate decision (§18.2), not a reuse.
PLAYER_SCRIM_A = 0.94

# The transport row hangs from the page's own bottom margin, so its y is the
# play diamond's size walked back from the reference edge — derived, and the
# scrub's hit band is derived from IT, so neither can drift alone.
PLAYER_BAND_Y = REF_H - SP_PAGE - SHAPE_ENTRY                    # 800
PLAYER_SCRUB_HIT_Y = PLAYER_BAND_Y - SP_XL - HIT_MIN             # 736
# ``paint_progress``'s own origin, centred inside the hit band.  The hit band
# is the control and the 2 px hairline is only what it looks like — a scrub
# you cannot grab is the one broken-feeling thing this page could ship.
PLAYER_SCRUB_Y = PLAYER_SCRUB_HIT_Y + (HIT_MIN - PROGRESS_ROW_H) // 2  # 751

# A SHAPE_ICON 44 diamond's glyph.  SETTINGS_GLYPH 23 belongs to a 60 diamond
# (23 × 44/60 ≈ 17); HEX_GLYPH 18 belongs to a hexagon, whose interior is
# wider than a diamond's at the same size.
PLAYER_GLYPH = 17

# The volume block: mute diamond · track · readout, always visible.  The track
# is its own width — PROGRESS_LEN 250 is the resume hairline's and would not
# fit the band.  The whole block is derived from its parts so it cannot
# disagree with them, and its x is walked back from the stream diamonds so the
# band's right half packs against the content edge with SP_XL between groups.
VOL_TRACK_W = 120
VOL_READOUT_W = 30
PLAYER_VOL_W = SHAPE_ICON + SP_SM + VOL_TRACK_W + SP_SM + VOL_READOUT_W  # 214
PLAYER_STREAMS_W = 4 * SHAPE_ICON + 3 * SP_SM                    # 206
PLAYER_STREAMS_X = REF_W - SP_PAGE - PLAYER_STREAMS_W            # 1194
PLAYER_VOL_X = PLAYER_STREAMS_X - SP_XL - PLAYER_VOL_W           # 960
#: The 1 × 8 tick marking neutral 100 on the volume track — and a chapter
#: tick, if chapters ever land.
PLAYER_TICK = (1, 8)

# Five two-character rows do not need MENU_W_HIDE's 248.
PLAYER_MENU_W_SPEED = 152
# The More flyout (§18.12): "SPEED" with its rate trailing and a submenu
# triangle, and "POP OUT".  MENU_W_FILTER's 210 rather than a new number —
# Filter is the app's other cascading menu, and its rows are the same shape:
# a label, a right-hand mark, an arrow.  The speed panel that opens beside it
# keeps its own 152.
PLAYER_MENU_W_MORE = MENU_W_FILTER

# The pop-out window's floor (§18.12).  The band hangs from the page's own
# edges, so the only thing a small window can break is the two halves of the
# transport crossing: play + slots + the time readout on the left, the volume
# block + SP_XL + the streams on the right.  1024 clears that with the
# readout's 260 to spare; the height is its 16:9.
PLAYER_WINDOW_MIN_W = 1024
PLAYER_WINDOW_MIN_H = 576
#: The left half of the band as the page places it: SP_PAGE, the play diamond,
#: SP_M, two slots and their SP_SM, SP_XL, then a 260 px time readout.
PLAYER_BAND_LEFT_W = (SP_PAGE + SHAPE_ENTRY + SP_M + 2 * SHAPE_ACTION + SP_SM
                      + SP_XL + 260)
assert PLAYER_BAND_LEFT_W + (REF_W - PLAYER_VOL_X) <= PLAYER_WINDOW_MIN_W

# §18.17 — NEXT EPISODE, beside the Logged control on the top scrim: an
# accent hexagon SHAPE_ACTION tall, centred on the back diamond's axis like
# the control it sits beside, PLAYER_END_GAP to its left.  320 holds
# "NEXT EPISODE · S12 E24 · 10" at T_BUTTON, the clock included.
PLAYER_END_NEXT_W = 320
PLAYER_END_GAP = SP_M

assert PLAYER_BAND_Y == 800 and PLAYER_SCRUB_HIT_Y == 736
assert PLAYER_SCRUB_Y == 751
assert PLAYER_VOL_X == 960 and PLAYER_VOL_X + PLAYER_VOL_W == 1174
assert PLAYER_BAND_Y + SHAPE_ENTRY == REF_H - SP_PAGE
# The scrub's hit band must clear the transport row exactly, and the chrome's
# lower scrim must be tall enough to hold everything drawn on it.
assert PLAYER_SCRUB_HIT_Y + HIT_MIN + SP_XL == PLAYER_BAND_Y
assert REF_H - PLAYER_SCRIM_B <= PLAYER_SCRUB_HIT_Y

# ----------------------------------------------------------------------------
# 8.16 the picker — §21.  A device face: a scale, four switches, a readout,
# a trigger, and the aperture it opens into.
#
# **8.16, and not 8.14, which was used twice** until 2026-09-05, when the rail
# popups became 8.19.  This file carried the heading
# `8.14` on both the still block (STILL_VOID, REPOS_*, which also sits
# physically before 8.10) and the rail popups (SEEALL_*, ADD_*).  That
# collision is pre-existing, is recorded in §13 rather than repaired in
# passing, and a builder reading the file must not conclude the numbering is
# free-form.
#
# **The load-bearing decision is that this is a device face and not a page.**
# The design went through seven forms and six of them were the same mistake: a
# band of chrome above a band of content, 1186–1216 wide and 300–690 tall.  An
# instrument's controls are small and its readout is large, and all six had
# that backwards.  At rest the picker is 1280 × 120 — thirteen percent of the
# window's height, an edge rather than a panel — and it OPENS to CHOOSE_OPEN_H
# only when it has an answer.  A later revision that starts making it taller at
# rest is turning it back into a page.  (§21.0 says "422" here; that number did
# not close against §21.6's aperture, and the correction is at CHOOSE_OPEN_H
# below rather than repeated in every sentence that mentions it.)
#
# The sweep's 2.2 s, its 3.0 and its two exponents are **behaviour, not
# theme**, and live in `choose_popup.py` — §18.8 settled that, the way
# PROSE_COMMIT_MS did in §19.  No new colour, no new glyph, no new type role.

CHOOSE_W = CONTENT_W - 2 * SP_PAGE               # 1280
CHOOSE_H = 120                                   # what the tallest column needs
# SP_XL 20 as the inset, **not SEEALL_PAD 26.**  26 is a panel's inset and
# there is no panel here: the four modal surfaces that use it all have a
# `panel()` behind their contents, and this has a face.
CHOOSE_PAD = SP_XL

# The comb.  Fifty-six ticks, three minutes each, 36 → 204, one per bin, tick
# height proportional to how many owned titles fall in that bin.
#
# **Why a histogram at all, when the user asked for three options and gets
# three options.**  The bracket detents: it rests only at `under 100`, `100 to
# 130`, `over 130`, or open across the whole scale.  What the histogram adds is
# not choice — it is the REASON the three cuts fall where they do.  Measured on
# the real library: median 101, and the three bands hold 1,902 / 1,749 / 492.
COMB_LO = 36               # minutes at the left edge
COMB_BIN = 3               # minutes per tick
COMB_BINS = 56             # 36 → 204, and the last bin is 204+
COMB_PITCH = 8
COMB_TICK_W = 2
COMB_W = COMB_BINS * COMB_PITCH                  # 448
COMB_H = SHAPE_ICON                              # 44 — a zone must clear HIT_MIN

# **TV gets its own scale, and this is §21.13's largest unanswered question
# answered** — by Ian, 2026-08-25.  `runtime_min` holds the EPISODE length, so
# on the movie comb a series library is a spike under 30 minutes and the three
# detents are meaningless: measured, 141 of 148 owned series read "under 100".
# 6 → 90 at one and a half minutes a bin is the same 56 ticks over the range
# episodes actually occupy — measured, median 44, and only 3 of 148 fall past
# the top.  The bracket relabels with it; see `choose_popup.SCALES`.
#
# A float bin, and the only one in this block: episode lengths cluster at 22,
# 24 and 44 minutes, and a 2-minute bin would put 22 and 24 in one tick and
# flatten exactly the structure the comb exists to show.
COMB_TV_LO = 6
COMB_TV_BIN = 1.5

# **The aperture is the same width as the comb, and that is not a coincidence
# to be tidied away later.**  APERTURE_W is BINS × PITCH, so the tick the
# playhead seated on stands directly over its own picture.  Change the bin
# count or the pitch without changing this and the mechanism becomes
# decoration; the assert below is there to stop it.
APERTURE_W = COMB_W                              # 448
APERTURE_H = APERTURE_W * 9 // 16                # 252

# Four slots: Watchlist · No adult · Not logged · 4K only.  Each 44 × 22 with
# its ends cut at 45° — TOP4_SLOT_HEX and the `Logged` control (§8.11) already
# notch that way, and §4 allows exactly one rectangle in the app, which the
# tile has.
CHOOSE_SLOT = (44, 22)
CHOOSE_SLOT_NOTCH = CHOOSE_SLOT[1] / 2.0
CHOOSE_SLOT_PITCH = 112
CHOOSE_SWITCH_X = CHOOSE_PAD + COMB_W + SP_PAGE  # 508

# The trigger.  SHAPE_ACTION tall, and its right edge lands on the 20 px inset.
CHOOSE_TRIGGER = (132, SHAPE_ACTION)
CHOOSE_TRIGGER_X = CHOOSE_W - CHOOSE_PAD - CHOOSE_TRIGGER[0]      # 1128
CHOOSE_COMB_Y = 38

# The odometer: five wheels of 24 on 1 px hairlines, plus a 16 px bezel each
# side that the chamfer cuts.  T_NUMERAL 18 and **no new type role** — that
# role already exists for the rank inside a Top 4 triangle.
ODO_CELL = 24
ODO_DIGITS = 5
ODO_BEZEL = 16
ODO_W = ODO_DIGITS * ODO_CELL + 2 * ODO_BEZEL    # 152
ODO_H = 34
# **§21.1's own arithmetic does not close here, and this is the correction.**
# The table gives the odometer as "156 × 34 at x 978" and derives it in the
# same row as "five wheels of 24 … plus a 16 px bezel each side" — which is
# 152, not 156.  Either width at 978 runs into the trigger at 1128: 978 + 152
# is 1130 and 978 + 156 is 1134.  So the x is DERIVED from the trigger rather
# than stated, and it lands on a number that turns out to be exact:
# 1128 − 20 − 152 = 956, which is precisely where the switch column's four
# pitches end (508 + 4 × 112).  The face's whole row is one arithmetic again,
# and the asserts below are what keep it that way.
ODO_X = CHOOSE_TRIGGER_X - SP_XL - ODO_W         # 956


# Open: the face, a gap, and the picture.  **The face does not move when it
# opens**; only the aperture's height changes.
#
# **382 and not §21.1's 422, and that is the second place the section's
# arithmetic does not close.**  §21.1's table gives `Open | 1280 x 422 |
# 120 + SP_SM + 292`, which needs a 292-tall block under the face; §21.6 gives
# the aperture as `448 x 252, exactly 16:9` and puts *title, year, runtime,
# Play and Again* INSIDE it.  The two cannot both be right, and 252 is the one
# with a derivation behind it -- APERTURE_W x 9 / 16, asserted below.  The
# leftover 40 would have been an action row under the picture, and 40 is under
# HIT_MIN 44 anyway, so the version that closes is also the version that does
# not put an illegal hit target on screen.  The five things live in the
# aperture, as §21.6 says.
CHOOSE_OPEN_H = CHOOSE_H + SP_SM + APERTURE_H    # 382

# §21.12 — the way in, on Explore's header band.  168 wide in the 558 px the
# band leaves between Hide's right edge (502) and the search bar (1060).
CHOOSE_HEX_X = 514
CHOOSE_HEX_W = 168

assert APERTURE_W == COMB_BINS * COMB_PITCH      # §21.1 — or the alignment is a lie
assert APERTURE_W * 9 == APERTURE_H * 16
assert COMB_H >= HIT_MIN
# The face has to hold its own row: comb, switches, odometer and trigger, all
# inside CHOOSE_W with the inset at both ends.  Written as an assert rather
# than described, because four x positions that no longer add up is precisely
# the failure a comment cannot catch.
assert CHOOSE_SWITCH_X + 4 * CHOOSE_SLOT_PITCH == ODO_X
assert CHOOSE_TRIGGER_X >= ODO_X + ODO_W
assert CHOOSE_TRIGGER_X + CHOOSE_TRIGGER[0] + CHOOSE_PAD == CHOOSE_W
# The comb, plus the scale row under it — the two ends and the bracket's
# label, which is where §21.2's `204+` is actually drawn.
CHOOSE_SCALE_Y = CHOOSE_COMB_Y + COMB_H + SP_XS                   # 88
assert CHOOSE_SCALE_Y + T_MICRO.px <= CHOOSE_H
# And the switches' micro-label row above, which must clear the face's top.
assert CHOOSE_COMB_Y - T_MICRO.px - SP_XS >= 0
# And the way in has to fit the gap it was measured into.
assert CHOOSE_HEX_X >= 502 and CHOOSE_HEX_X + CHOOSE_HEX_W <= REF_W - SP_PAGE - SEARCH_W

# 8.17 unresolved files — §22.  Window 8: what Match parked on the left, ten
# catalogue titles on the right, shaded by how much of the answer each holds.
#
# **Two columns and a fixed ten, because the window is a worklist and not a
# page.**  The left column never changes width and the ten slots never change
# height, so nothing on screen moves as the selection walks down the list —
# which is the whole ergonomic case for a window that exists to be gone
# through 91 times in a sitting.  A row block that grew and shrank with the
# number of suggestions would move the footer under the pointer between
# presses, and the press it would land on is the destructive one.
#
# No new colour, no new type role, no new shape.  The shade is ACCENT_BASE at
# an alpha, which the picker's dimmed switch (§21.3) already established as
# this system's way of saying "on, and worth less".
UNRES_LIST_W = 340          # a folder name at T_TILE_TITLE, and a count beside
UNRES_SUG_W = 600           # a title, its year, and four facts on one line
UNRES_W = 2 * SET_PAD + UNRES_LIST_W + SP_XL + UNRES_SUG_W        # 1012

# The evidence panel: four lines about the thing being decided.  The two data
# lines are PROGRESS_ROW_H rather than T_TILE_META's 10.5 for §11.4.7's reason
# — the same band holds a running count in Manage Data, and a band sized to
# its shortest possible content moves when the content changes.
UNRES_EV_TITLE_H = RAIL_HEAD_H                                    # 18
UNRES_EV_PATH_H = round(T_BODY.px * T_BODY.leading)               # 18
UNRES_EV_H = (UNRES_EV_TITLE_H + SP_S + UNRES_EV_PATH_H + SP_S
              + PROGRESS_ROW_H + SP_S + PROGRESS_ROW_H)           # 88
UNRES_EV_BAND_H = UNRES_EV_H + SP_XL + RULE_W + SP_XL             # 129

#: Ten.  Not a round number picked for the doc: the exact-title pass returns
#: more than ten for 59 of the 179 below_margin files in the live library and
#: fewer for the rest, so ten is where the list stops being a shortlist and
#: starts being a scroll.  A row is SET_ROW_H, which is HIT_MIN, which is what
#: makes each one legally clickable.
UNRES_ROWS = 10
UNRES_BODY_H = (UNRES_EV_BAND_H + T_MICRO.px + SP_SM
                + UNRES_ROWS * SET_ROW_H)                         # 589
UNRES_H = (SET_PAD + SET_HEADER_H + UNRES_BODY_H + SP_XL
           + SHAPE_ACTION + SET_PAD)                              # 758
assert UNRES_W == 1012 and UNRES_H == 758
assert UNRES_EV_BAND_H == 129 and UNRES_BODY_H == 589

#: The left column's list, and how many rows of it are on screen.  The 41 px
#: left over is a PEEK and not slack — SEEALL_PEEK's argument (§9.12): a list
#: cut exactly at a row boundary looks finished, and this one never is.
UNRES_LIST_H = UNRES_BODY_H - T_MICRO.px - SP_SM                  # 569
UNRES_LIST_ROWS = 12
assert (UNRES_LIST_ROWS * SET_ROW_H <= UNRES_LIST_H
        < (UNRES_LIST_ROWS + 1) * SET_ROW_H)

#: The right-hand column of a suggestion row: the share over the score.  Wide
#: enough for "100%" over "1.10 · contains" without wrapping — a wrapped
#: figure is a row that changed height, which §22.2 forbids.
UNRES_FIG_W = 124
UNRES_SEARCH_W = 260        # the way to a title no key on disk can reach

#: The accent hexagon, sized for its LONGEST label and not its shortest.  It
#: prints "Match all 148" on a folder, because the count a folder press acts
#: on is every file beneath it and not only the parked ones — so the number
#: has to be on the button, and the button has to be wide enough to hold it.
#: CONFIRM_BTN_W's 120 fits "Match" alone; the smoke test asserts the rest.
UNRES_BTN_W = 200
assert UNRES_BTN_W > CONFIRM_BTN_W

#: The shade, and the only two numbers in it.  Linear in share between them:
#: the floor is there so a row worth nothing is still a row and not a hole,
#: and the top is where TEXT_PRIMARY still reads without swapping to
#: TEXT_ON_ACCENT — one text colour down the whole column.
UNRES_SHADE_FLOOR = 0.06
UNRES_SHADE_TOP = 0.34


# 8.18 tidy names — §23.  Window 9: the films whose filename and whose matched
# title disagree, shown as a before over an after with the change marked.
#
# **It is Window 8's frame with different content, and that is the design.**
# Same 758 height, same 12-row list with the same 41 px of peek, same header
# band, same footer.  Two windows that do opposite halves of one job — what
# Match could not place, and what it placed under a name that disagrees —
# should not be two shapes to learn.  Only the columns differ: 280/760 here
# against 340/600 there, because a filename twice over needs the width and a
# change class needs almost none.
TIDY_CLASS_W = 280          # "accents and punctuation" and a count
TIDY_LIST_W = 760           # two filenames, one over the other, and a figure
TIDY_W = 2 * SET_PAD + TIDY_CLASS_W + SP_XL + TIDY_LIST_W          # 1112
TIDY_H = UNRES_H                                                   # 758

TIDY_ROWS = UNRES_LIST_ROWS                                        # 12
TIDY_LIST_H = UNRES_LIST_H                                         # 569
TIDY_BODY_H = T_MICRO.px + SP_SM + TIDY_LIST_H                     # 589
assert TIDY_W == 1112
assert (SET_PAD + SET_HEADER_H + TIDY_BODY_H + SP_XL + SHAPE_ACTION
        + SET_PAD) == TIDY_H

#: How many change classes the left column shows before it scrolls.  Films
#: have six classes and never scroll; television has thirteen (§23b), and
#: 13 × SET_ROW_H is 572 against a 569 list, with the summary lines still
#: to fit under it.  Nine rows leave 173 for the summary.
TIDY_CLASS_ROWS = 9
assert TIDY_CLASS_ROWS * SET_ROW_H + 4 * (PROGRESS_ROW_H + SP_XS) + SP_L <= TIDY_LIST_H

#: The right-hand figure on a row: what tells two copies of one film apart,
#: which is the only question the held class leaves a person to answer.
TIDY_FIG_W = 118
#: The accent hexagon, sized for "Rename 683" — the count is on the button for
#: the same reason Window 8's is (§22.4): a press that touches six hundred
#: files says six hundred before it is pressed.
TIDY_BTN_W = UNRES_BTN_W                                           # 200

# 8.20 startup, and the tray — §11.11.  The Startup screen (one On/Off row
# and two painted notes under it), and the app icon the tray, the taskbar,
# Alt-Tab and every title bar show.
#
# The icon invents nothing: it is the resume hero's play mark (8.4) — the
# ACCENT_BASE diamond with the play glyph on it — painted alone on a
# transparent square.  It is the one mark the app already uses to mean
# "Cinéma plays", it is §4's own shape family, and it costs no asset — the
# zero-asset rule (§5, §6: no image, GIF or icon file exists in the project)
# would otherwise have had to make its first exception for an .ico.
STARTUP_MENU_W = REMOTE_MENU_W     # On / Off needs no width — the Remote
                                   # screen's own reasoning, one row over
STARTUP_ROWS = 2                   # Start with Windows · Desktop shortcut
STARTUP_NOTE_LINES = 3             # what the fixed sentence under the rows may
                                   # spend, word-wrapped, before the status
                                   # lines start; counted so a status line
                                   # cannot ride up over it at a narrow width
STARTUP_STATUS_LINES = 4           # the Run entry's line — a quoted pythonw
                                   # path and a quoted main.py path wrap to
                                   # four at SETTINGS_MIN_W — before the
                                   # shortcuts' line starts under it
APP_ICON_SIZES = (16, 20, 24, 32, 48, 64, 128, 256)
                                   # Windows picks the nearest of these for
                                   # the tray (16/20/24 by DPI), the taskbar
                                   # (24/32), Alt-Tab (48/64) and the title
                                   # bar (16/20); one size scaled would blur
                                   # at every other
APP_ICON_GLYPH = HERO_PLAY_GLYPH / HERO_PLAY
                                   # the glyph's share of the side — the
                                   # hero's own ratio, so the icon IS the
                                   # hero's mark and not a redrawing of it
APP_ICON_INSET = 1 / 16            # the diamond's tips pulled in from the
                                   # square's edge, so antialiasing does not
                                   # clip them to a flat pixel at 16 px
assert 0.3 < APP_ICON_GLYPH < 0.4
assert APP_ICON_SIZES == tuple(sorted(set(APP_ICON_SIZES)))

# ============================================================================
# §9 WINDOW CHROME
# The four real OS windows, and the one timing that shapes the boot.  These
# were never part of the palette and do not change when it does.
# ============================================================================

SPLASH_W, SPLASH_H = 560, 340
SPLASH_RADIUS = 14          # corner radius of the frameless splash
SPLASH_MIN_MS = 1400        # splash is never shown for less than this

# The main window now opens at, and may not shrink below, the design's own
# reference frame.  It used to be 1120 × 700 with an 820 × 520 minimum, which
# no page could actually honour: Explore's header alone runs to x 1400 and the
# Top 4 block is 606 wide.  Rather than invent a collapsed form for every
# composition, the window is pinned to the artboard and the layouts stay exact.
# The cost is that the app no longer opens on a display shorter than 900 px.
MAIN_W, MAIN_H = REF_W, REF_H
MAIN_MIN_W, MAIN_MIN_H = REF_W, REF_H

# **520 × 540, and the height is the slot menu's arithmetic, not the root's.**
# It opened at 400 until §11.2 put a fifth row in the Top 4 slot menu.  The four
# lines run y 187 · 211 · 235 · 259 · 283 at TOP4_LINE_H 24, and a five-row
# FlyoutMenu is 2 * MENU_PAD[1] + 5 * MENU_ROW_H = 240 tall.
#
# **Rank 3 is the worst case, and it is the one this number is set by.**  Its
# line is low enough that "above" runs off the top and high enough that "below"
# needs its bottom, SP_SM, the panel and SET_PAD: 259 + 10 + 240 + 26 = 535.
# Rank 4's menu has only four rows (no Move down) and wants 515; rank 2 wants
# 511.  Two wrong answers were written before this one — 400 could draw none of
# them, and 480 was picked by taking rank 2 for the worst case.  The lesson is
# in TOP4_SLOT_MENU_FLOOR below: assert the arithmetic, do not narrate it.
#
# The MINIMUM is deliberately unchanged.  Nothing fits at 320, including the
# four-row menu that shipped in August, so the menu clamps its own height and
# scrolls there — FlyoutMenu.set_max_height, which the suggestion panel already
# relies on.  Growing the opening size is what stops that being the normal case.
SETTINGS_W, SETTINGS_H = 520, 540
SETTINGS_MIN_W, SETTINGS_MIN_H = 420, 424

# The settings window does not have to grow to hold its own design: the root
# spends 282 of the content height it opens with, and still fits at the
# minimum.  Checked here because it is the reason the opening size did not
# change when §11 landed — and why the FLOOR rose 320 → 364 when the fourth
# row did (§11.9, 2026-09-05): 282 + 2 × 26 is 334, and 320 no longer held it.
# It rose again, 364 → 380, for the fifth row (§11.10, 2026-09-06), and a
# third time, 380 → 424, for the sixth (§11.11, 2026-09-20): 370 + 2 × 26 is
# 422, and the floor keeps the 2 px of slack the second rise left it, so the
# assert below is the same sum every time and not a new one.
assert SET_ROOT_FIXED_H <= SETTINGS_H - 2 * SET_PAD          # 118 px of slack
assert SET_ROOT_FIXED_H <= SETTINGS_MIN_H - 2 * SET_PAD      # 2 at the floor

# The arithmetic SETTINGS_H exists for, checked rather than described.
# ``Top4Screen`` lays its lines out from ``body_top`` — SET_PAD + SET_HEADER_H —
# plus its own TRI_H and SP_XL; TOP4_PICKER_TRI_H restates that 92 here so the
# two cannot drift apart silently.
TOP4_PICKER_TRI_BASE, TOP4_PICKER_TRI_H = 96, 92
TOP4_LINE_1_TOP = SET_PAD + SET_HEADER_H + TOP4_PICKER_TRI_H + SP_XL
assert TOP4_LINE_1_TOP == 187
assert TOP4_LINE_1_TOP + 4 * TOP4_LINE_H == 283

#: The shortest settings window that can drop rank 3's five-row menu BELOW its
#: line, which is the only side that fits at all.  535 — see above.
TOP4_SLOT_MENU_FLOOR = (TOP4_LINE_1_TOP + 3 * TOP4_LINE_H + SP_SM
                        + (2 * MENU_PAD[1] + 5 * MENU_ROW_H) + SET_PAD)
assert TOP4_SLOT_MENU_FLOOR == 535
assert SETTINGS_H >= TOP4_SLOT_MENU_FLOOR
# The slot menu is right-aligned to the content edge, so it also has to fit
# ACROSS the narrowest the window goes.  Asserted here rather than beside
# TOP4_SLOT_MENU_W because that is 300 lines above the number it depends on.
assert TOP4_SLOT_MENU_W + 2 * SET_PAD <= SETTINGS_MIN_W

# Manage Data.  The minimum exists to protect the READOUT specifically:
# everything above it is fixed, so the readout is the only band that can be
# squeezed, and a three-line progress display cannot show progress.
#
# **Both heights grew by 64 when the fifth band landed** (§11.4.11): a
# SET_ROW_H row and the SP_XL above it.  The window got taller rather than the
# readout getting shorter, because the readout's height is the one number in
# this window that was chosen for a reason — eleven lines at 700, ten at the
# minimum — and spending it on a band would have left seven and five.
# **And by 64 again for the seventh, the backup row (§11.8, 2026-09-05)**,
# for the same reason.  892 opens under a 900-tall display's working area
# only just; the minimum, 872, is what a 900 display actually gets and the
# readout keeps its ten lines there.
BACKUP_BAND_H = TIDY_BAND_H        # 64 — the seventh, §11.8
MANAGE_W, MANAGE_H = 720, 892
MANAGE_MIN_W, MANAGE_MIN_H = 640, 872
assert MANAGE_H - MANAGE_MIN_H == 20

# Exclude folders — Window 11 (§11.5).  The root folders band's second door:
# every configured root with the folders under it, expanded on demand, and a
# tick that shuts one out of Scan.  Manage Data's width, so a path that fits
# a root row fits a folder row; twelve rows because it is Window 8's list
# depth and the rows are the same SET_ROW_H.
EXCLUDE_W = MANAGE_W                                               # 720
EXCLUDE_ROWS = UNRES_LIST_ROWS                                     # 12
EXCLUDE_INDENT = SP_XL              # 20 per level — one rail gap, so depth
                                    # reads at a glance without eating the row
EXCLUDE_TRI_W = 8                   # the expand triangle: SET_MARK's width
EXCLUDE_TRI_H = 8                   # less the diamond's points, so the two
                                    # glyphs in a row weigh the same
EXCLUDE_H = (SET_PAD + SET_HEADER_H + T_MICRO.px + SP_SM
             + EXCLUDE_ROWS * SET_ROW_H + SP_XL + PROGRESS_ROW_H + SET_PAD)
assert EXCLUDE_H == 683

# ------------------------------------------------------------------ identity
APP_NAME = "Cinéma"
APP_VERSION = "0.1.0"
