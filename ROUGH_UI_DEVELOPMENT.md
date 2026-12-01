# Rough UI Development

> ## ARCHIVE — NOT A REFERENCE
>
> **Do not consult this document to find out how anything works.** It is a record of rough
> drafts: what was considered, what was chosen, and why. It was written before the code and
> has not been kept in step with it.
>
> **`LAYOUT.md` is the reference.** Where this document and the source disagree, the source
> is right and this one is simply old — do not "fix" it to match, because the drafts are the
> whole point of keeping it.
>
> Read it for one reason only: to recover the reasoning behind a decision, or to see which
> alternatives were rejected before the current answer was picked.

**Cinéma — home screen.** Working design record, written 22 August 2026. Both pages it
describes have since been built; see `LAYOUT.md` §5, §8 and §9 for what actually exists.

The chosen direction is **Facet**. Everything in sections 2–8 specifies Facet exactly, at
1440 × 900. Section 9 records the nineteen alternatives it was chosen from, and section 10
lists what is still open.

Design canvas (all twenty mockups, four pages):
<https://claude.ai/code/artifact/4359454c-2ae0-4042-b548-13e1aaed1d40>

---

## 1. What the screen is for

The front page today is a wordmark and a gear. This design turns it into the app's actual
home: the one screen that answers *what was I watching*, *what should I watch*, and *what
else is there* without a menu, a search field or a second click. It keeps the project's
existing constraint of **no image assets** — every thumbnail is drawn in code.

Four content regions, in descending order of how often they are used:

| Region | Question it answers | Weight |
|---|---|---|
| Resume watching | "Put me back where I was" | Dominant — largest single object |
| Recently watched | "The thing from Tuesday" | Dense, scannable |
| Watchlist | "What did I mean to get to" | Dense, scannable |
| Top four this week | "What's worth knowing about" | Editorial, decorative |

Two controls sit outside those regions: **Settings** (top left) and **Explore** (top,
between Settings and the top-four block).

---

## 2. The shape rule

This is the organising constraint of the design, and the reason it looks the way it does:

> **Nothing on the screen is a rectangle except the tiles in the two rows.**

Everything else is built from one shape family. In Facet that family is the **diamond**
(a square on its point) and its stretched relative the **elongated hexagon**. The settings
button, the play button, the small icon buttons and the Resume hero are all diamonds; the
Explore button and the two pill buttons are hexagons; the top-four block is triangles; the
progress marker is a triangle; the rail-end actions have no container at all.

Two consequences worth stating, because they are deliberate and will look like bugs
otherwise:

- **The "See all" and "Add title" actions are underlined text, not buttons.** A button box
  here would be a rectangle. They are marked instead with a 1.5 px accent underline.
- **The progress indicator is a hairline, not a bar.** A 2 px rule with a filled portion and
  a small triangular marker at the playhead, rather than a rounded track.

The tiles stay rectangular on purpose. They are the one place where the content *is* a
frame of film, the shape is doing real work (16:9), and there are enough of them that any
other shape would read as noise.

---

## 3. Grid and vertical rhythm

Artboard **1440 × 900**, page padding **40 px** on all four sides, so the content box is
**1360 × 820**. The page is a single vertical flex column; nothing is absolutely positioned
except the Explore button.

| Band | Height | Contents |
|---|---|---|
| Header | 210 | Settings · Explore · Top four |
| spacer | 34 | |
| Resume | 250 | Hero diamond + text column |
| spacer | 34 | |
| Rails | 292 | Two rows of 136, 20 px apart |
| | **820** | |

The rails band is `flex: 1`, so it absorbs any rounding; the two bands above it are fixed.
At the minimum window size the rails are the first thing to compress.

---

## 4. Palette

All colours live in one place. Names below map onto the existing `app/theme.py` convention.

| Token | Value | Used for |
|---|---|---|
| `BG_BASE` | `#14161B` | Page background |
| `BG_PANEL` | `#1C1F27` | Every control surface — settings, icon buttons, secondary pill |
| `FG_PRIMARY` | `#EDEFF3` | Titles, tile names, rank numerals |
| `FG_MUTED` | `#8A909C` | Episode line, settings glyph, micro labels |
| `FG_DIM` | `#7C8290` | Tile meta ("1h 12m left"), "47 min left" |
| `LINE` | `rgba(138,144,156,.32)` | Control borders, section rules |
| `TRACK` | `rgba(138,144,156,.24)` | Unfilled progress |
| `ACCENT` | `#4E7BFF` | Progress fill, Explore fill, Resume fill, legend numerals, bullets, underlines |
| `ON_ACCENT` | `#FFFFFF` | Text and glyphs sitting on accent |

Contrast note: `FG_DIM` on `BG_BASE` is roughly 4.6:1, `FG_MUTED` roughly 5.6:1 — both clear
AA for the sizes used. The accent on the page background is about 4.4:1, which is fine for
the 10 px "RESUME WATCHING" label only because it is bold and tracked; if that label ever
loses its weight or tracking, lighten the accent for that one use.

---

## 5. Type

One family: **Epilogue** (Google Fonts), weights 400 / 500 / 600 / 800. Fallback stack
`'Epilogue', 'Helvetica Neue', sans-serif`.

| Role | Size / weight | Tracking | Case |
|---|---|---|---|
| Resume title | 40 px / 800, line-height 1.04 | −1.2 px | As typed |
| Section head | 15 px / 600 | +1.4 px | Upper |
| Micro label | 10 px / 600 | +2.6 px | Upper |
| Button label | 11.5 px / 600 | +1.6 px | Upper |
| Tile title | 12.5 px / 600 | +0.1 px | As typed |
| Tile meta | 10.5 px / 400 | +0.3 px | As typed |
| Episode line | 13 px / 400, line-height 1.4 | 0 | As typed |
| Rank numeral | 18 px / 800 | 0 | — |

The single 800-weight headline against everything else at 600 or below is what carries the
hierarchy; there is no third display face.

---

## 6. Elements, one by one

### 6.1 Settings — top left

- **Shape** 60 × 60 diamond, `clip-path: polygon(50% 0, 100% 50%, 50% 100%, 0 50%)`.
- **Position** flush to the content box origin: x 40, y 40. It sits at the very top of the
  header band, level with the "TOP FOUR THIS WEEK" label on the other side.
- **Fill** `BG_PANEL`, 1.5 px inset border in `LINE`, gear glyph 23 px in `FG_MUTED`.
- **Why a diamond and not a circle** the circle version reads as a generic app chrome
  control; the diamond ties it to the hero and the icon buttons, so the whole screen reads
  as one system.
- **States (to build)** hover lightens the fill one step and turns the glyph `ACCENT`;
  focus does the same plus an outer accent hairline; pressed shrinks 1 px.

### 6.2 Explore — top, left of centre

- **Shape** elongated hexagon, 56 px tall, 30 px horizontal padding,
  `clip-path: polygon(20px 0, calc(100% - 20px) 0, 100% 50%, calc(100% - 20px) 100%, 20px 100%, 0 50%)`.
- **Position** horizontally centred on **x = 447**, y 46. That is the midpoint of the gap
  between the settings diamond (ends at x 100) and the top-four legend (starts at x ≈ 794) —
  it is centred *in its own space*, not on the page. Centring it on the page put it hard up
  against the legend and left a hole on the left.
- **Fill** solid `ACCENT`, white label, compass glyph 20 px.
- **Weight** it is the only solid accent object in the header, which is what makes it read
  as the primary way out of this screen.

### 6.3 Top four this week — top right

The one region the shape rule turns into a picture rather than a control.

- **Four triangles**, base 176 px, height 170 px, **interlocked**: each is offset 88 px from
  the last (half a base), and they alternate direction — 1 and 3 point **down** (wide edge
  at the top), 2 and 4 point **up**. Together they occupy **440 × 170** and read as a single
  zigzag range rather than four separate objects.
- **Stacking** z-index descends with index, so triangle 1 overlaps 2, 2 overlaps 3, and so
  on. This is what makes the interlock look woven rather than merely adjacent.
- **Rank numeral** 18 px / 800 white, inside each triangle at its wide end — 14 px from the
  top on the down-pointing ones, 12 px from the bottom on the up-pointing ones.
- **Legend** the titles cannot live inside the triangles or under them (the interlock leaves
  no room), so they sit as a **numbered list to the left**, 26 px away: accent numeral at
  11 px, title at 12.5 px, rows 9 px apart. Reading order is legend-then-picture, which is
  the right way round for a chart-like element.
- **Label** "TOP FOUR THIS WEEK" as a micro label, right-aligned above the triangles, 10 px
  clear.
- The whole group is right-aligned to x 1400 and is 606 px wide overall.

### 6.4 Resume watching — centre left

- **Hero** 272 × 272 diamond containing a film wash (see §7). Inside it, centred, a 62 × 62
  accent diamond holding a 22 px play glyph.
- **Text column** 398 px wide, 36 px to the right of the hero, vertically centred against it:
  1. `RESUME WATCHING` micro label in `ACCENT`
  2. +13 px — title, 40 px / 800
  3. +11 px — `Season 2 · Episode 4 — "Brine"` in `FG_MUTED`
  4. +18 px — progress row: a 250 × 2 px `TRACK` rule, filled to 62 % in `ACCENT`, with a
     9 px accent triangle pointing down at the playhead, then `47 MIN LEFT` as a micro
     label in `FG_DIM`
  5. +22 px — actions: **Resume** (hexagon pill, 48 tall, accent fill, play glyph),
     **Start over** (hexagon pill, 48 tall, panel fill + border, rewind glyph),
     **+** (48 px diamond, panel fill + border). 12 px apart.
- **Hit targets** every action here is 48 px tall. Nothing in the design is below 44.
- **Why this size** at 272 px the hero is unmistakably the largest object on the screen but
  still leaves the right third of the band empty, which is what stops the page feeling
  crowded. Earlier drafts ran the hero at 512 × 288 and the whole screen tipped over.

### 6.5 The two rails — bottom

Identical structure, different content and different end action.

**Row head** (18 px tall): a 10 × 14 accent triangle bullet, the section name at 15 px / 600
uppercase, then a 1 px `LINE` rule running to the right edge of the content box.

**Track** (108 px tall), left to right:

- **Tiles**, 150 px wide, 14 px apart, in a clipped overflow container. Each tile is
  a **150 × 84 rectangle** (the film wash), then +8 px the title at 12.5 px / 600, then
  +3 px the meta at 10.5 px / 400 in `FG_DIM`. Titles and meta both truncate with an
  ellipsis.
- **Seven tiles fit; the eighth clips at the container edge.** That is deliberate — it is
  the only cue that the rail scrolls.
- **Recently watched** tiles carry a 3 px progress strip along the bottom edge of the
  thumbnail, filled in `ACCENT`.
- **Watchlist** tiles carry a 22 px circular chip in the top-right corner, 6 px inset, panel
  fill, accent bookmark glyph.
- **End controls**, 24 px after the rail, 10 px apart: two 44 px **diamond** icon buttons
  (chevron left, chevron right), then the text action — `SEE ALL →` on the first row,
  `ADD TITLE +` on the second — set at 11.5 px / 600 uppercase with a 1.5 px accent
  underline and no box.

---

## 7. The film wash — thumbnails without image assets

The project has no image files and this design does not add any. Every thumbnail, poster and
hero is generated the same way, which means it will port to `QPainter` directly.

Each wash is two layers:

1. **A two-stop linear gradient.** Hue comes from a fixed eight-value table
   (`266, 18, 198, 42, 320, 152, 6, 214`), rotated by a per-theme offset; saturation and
   lightness come from the theme (Facet: 40 % → 34 % saturation, 38 % → 13 % lightness, at
   140°). Item *n* uses hue *n* mod 8, so the same title always gets the same colour.
2. **One motif**, also selected by *n* mod 8, drawn as flat polygons at low opacity over the
   gradient:

   | # | Motif |
   |---|---|
   | 0 | Peak — a large triangle with a smaller one nested inside |
   | 1 | Horizon — a hard diagonal split with a bright edge |
   | 2 | Rake — four leaning parallel bars |
   | 3 | Levels — six vertical bars of varying height |
   | 4 | Chevrons — three nested V shapes |
   | 5 | Cross — two crossed diagonals |
   | 6 | Steps — four rising blocks |
   | 7 | Fan — five thin wedges from the top-left corner |

3. A vignette: `inset 0 -20px 32px -18px rgba(0,0,0,.75)`.

Because the motifs are all straight-edged polygons they survive being clipped into a
triangle, a diamond or a rectangle without looking broken — which is the whole reason the
shape rule is affordable.

---

## 8. What this changes in the current build

> **Landed. This section is a record, not a to-do list.** Everything in the table below was
> built on 2026-08-22, and the identifiers in it are the ones that existed at the time:
> `GearButton` is now `SettingsButton` and `FrontPage` is now `HomePage`. Nothing else here
> has been edited — the point of this section is what the change *was*, and rewriting the
> before column would destroy that. Current names live in `LAYOUT.md` §16.

Read against `LAYOUT.md` §3 and §6:

| Today | This design |
|---|---|
| Gear is **bottom-right**, 24 px from each edge | Settings moves to **top-left**, 40 px from each edge |
| Gear is a 52 px circle | 60 px diamond; the `GearButton` paint code changes shape, not structure |
| Front page is a centred wordmark + subtitle | Wordmark block is replaced entirely by the four regions |
| One control on the whole page | Roughly twenty interactive targets |
| `AppContext.errors` and `vlc_version` unread | Still unread — see §10 |

Concretely, in the existing file map:

- **`app/theme.py`** — the palette table in §4 replaces the brass palette. The font stack
  becomes a single UI family. Font sizes, tracking and the layout margins in §3 and §5
  should move here too; `LAYOUT.md` §6 already flags that they are currently hard-coded in
  the widget modules.
- **`app/widgets.py`** — `GearButton` keeps its `QAbstractButton` base and its
  custom-painted approach, but paints a diamond and moves to the top-left anchor in
  `FrontPage.resizeEvent()`. It needs siblings: a `HexButton` (Explore, Resume, Start over),
  a `DiamondIconButton` (chevrons, plus) and a `TextAction` (See all, Add title).
- **`app/main_window.py`** — `FrontPage` gains the four regions. The gear stays a floating
  overlay child so it can sit over a video surface later; the rest can be real layouts.
- **New: a wash painter.** One function that takes an index and a clip shape and paints
  §7. Everything that shows a thumbnail calls it.
- **New: a rail widget.** Fixed-height horizontal strip, clipped, with the end-control
  group pinned right.
- **`smoke_test.py`** — the two existing gear-margin checks assert the *bottom-right*
  anchor and will fail; they need to become top-left. Add checks for the rail clip point and
  for the Explore button's x position, since both are computed rather than fixed.

Enter/Return still will not activate `QAbstractButton` subclasses (`LAYOUT.md` §3). With
twenty targets instead of one that stops being a curiosity and becomes a bug — override
`keyPressEvent` once on a shared base class.

---

## 9. The nineteen alternatives

Facet came out of twenty mockups on four canvas pages. Keeping the record because the
rejected ones mark the edges of the space.

**Page 1 — Treatments.** One fixed layout, five visual skins: `01 Reel` (brass and Playfair
on near-black), `02 Halogen` (neon noir), `03 Matinée` (light editorial print),
`04 Console` (monospace brutalist), `05 Palais` (art deco). Useful for settling colour and
type; the layout itself was conventional — a rounded-rectangle streaming app.

**Page 2 — Angular.** Same layout, no rounded rectangles: `06 Shard` (sheared),
`07 Hex` (honeycomb), `08 Prism` (isometric), `09 Construct` (constructivist),
`10 Fold` (notched facets). This is where the Resume block came down from 512 × 288 to
296 × 166 and the page stopped feeling top-heavy.

**Page 3 — Wild.** Composition broken deliberately: `11 Vertigo` (whole screen on a tilted
plane, tiles growing along the rail), `12 Massif` (extreme scale contrast), `13 Triptych`
(diagonal wedges), `14 Pivot` (radial fan), `15 Eclipse` (overlapping shingles). None of
these is buildable in Qt at reasonable cost, but `12`'s scale contrast and `15`'s overlap
both informed the final.

**Page 4 — Shapes.** Calm layouts under the §2 shape rule, four large triangles top-right in
all five: `16 Prow` (triangles, ink and burnt orange), `17 Orbit` (circles, cream and sage),
`18 Facet` ← chosen, `19 Arch` (half-rounds, paper and terracotta), `20 Blade` (pennants and
right triangles, bone and red).

Facet won on three counts: the diamond family reads as intentional rather than decorative;
the interlocked triangles give the top-right real presence without needing artwork; and the
dark ground suits a media player that will eventually have video playing behind it.

---

## 10. Open questions

Things the mockup shows but does not decide.

1. **Scrolling.** The rails clip at seven and a bit tiles. Do the chevrons page by a screen,
   scroll smoothly, or is the rail directly draggable? Nothing in the design implies an
   answer.
2. **Empty states.** First run has no recently-watched and no watchlist, and no title to
   resume. The Resume band is 250 px of nothing in that case.
3. **What Explore opens.** A second screen, a panel over this one, or a mode this screen
   switches into. The button's weight promises something substantial.
4. **Where `AppContext.errors` and `vlc_version` surface.** `LAYOUT.md` §1 notes both are
   written and never read. The obvious home is the settings window, which this design does
   not touch.
5. **The libVLC-missing state.** Today it is a subtitle string on the front page. There is
   no place for it in this layout.
6. **Long titles.** Everything truncates with an ellipsis at one line. A two-line tile title
   would change the rail height.
7. **Window resizing.** The design is specified at exactly 1440 × 900. The app's minimum is
   820 × 520, where this layout cannot hold — the top-four block alone is 606 px wide. Either
   the minimum goes up or the header needs a collapsed form.
8. **Which titles are real.** Every name on the mockup is invented placeholder content.

---
---

# Part two — Explore

Written 22 August 2026, after the home screen above was settled. Same rules apply: this is
the *designed* state, and `LAYOUT.md` holds what is built.

Design canvas (the chosen layout on page 1, the four rejected on page 2):
<https://claude.ai/code/artifact/6abfc8f9-bbfc-4e46-a91a-757da86615b9>

---

## 11. What the screen is for

The home screen answers *what was I watching* and *what should I watch*. Explore answers the
third question it deliberately left off: **what else is there**. It is a browsing surface over
the catalogue (dataset A), not over what the user owns, and it is the only page in the app
where the user narrows a set rather than picking from one already chosen for them.

`LAYOUT.md` §9 specifies its seven controls. Nothing there says where any of them go. These
five layouts are five answers to that, all under the §2 shape rule and the Facet palette.

---

## 12. The five layouts

All five carry the same seven controls, the same tile, the same wash. They differ only in
composition, so the comparison is honest.

| | Where the controls live | Results | Rows visible |
|---|---|---|---|
| **A · Crest** | 56 px band across the top | Horizontal genre rails | 5 |
| **B · Spine** | 112 px column down the left edge | Horizontal genre rails | 5, six tiles each |
| **C · Ribbon** | One 1360 × 64 sticky hexagon | Horizontal genre rails | 4 |
| **D · Compass** | Floating on a scrim in the bottom band | Horizontal genre rails, full-bleed | 4 + fade |
| **E · Field** | Same band as Crest | Genre sections wrapping 8-across | 2 sections, 16 titles each |

What each one was really testing:

- **Crest** — is Explore just Home with different content? Cheapest to build; `TileRow` drops
  straight in. Its weakness is that nothing distinguishes the two pages at a glance.
- **Spine** — can a persistent left column fix the Filter cascade? §9.4 calls that dropdown
  the fiddliest control in the planned UI, and its worst property is diagonal mouse travel
  toward a submenu. A left spine turns that into a straight sideways move. It costs 164 px of
  width, so rails show six tiles before the clip instead of seven, and it does *not* stop an
  open menu covering the first two rails — it fixes the travel, not the occlusion.
- **Ribbon** — should active filters be visible without opening anything? The ribbon carries
  chips naming each active dimension and its value, each with its own dismiss, plus CLEAR ALL.
  That answers §13's "how is a dimension cleared" outright. It costs a whole genre row, and
  chips are a control §9 does not list, so it is the largest addition to the plan.
- **Compass** — how far can "no container at all" go? Controls float on a page-coloured scrim
  in the bottom band beside the Home button, so results run from y 130 to the window edge. The
  pointer already lives in the bottom-right corner on this page. It forces the Filter cascade
  to open *upward* across three rows of results, which is the awkward direction and the place
  it has least room, and glyph-plus-micro-label is the least self-explanatory of the five.
- **Field** — should genre rows wrap instead of scrolling? Sixteen titles per genre instead of
  seven, no chevrons, no per-row scroll state, one vertical scroll. It breaks `TILE_W`: a
  wrapping grid takes its column width from the track, so eight columns across 1360 at `SP_ML`
  gaps makes the tile 157.75 wide, and Home and Explore stop rendering the same tile at the
  same size. And §9.7's highlight would expand above a *section* rather than a row.

**Crest won, with Compass's source toggle grafted onto it.** The reasoning:

1. Explore looking like Home is a feature, not a bug — the tile, the rail, the clip cue and
   the highlight are all shared, and a layout that keeps them shared keeps `TileRow` shared.
2. Five rows beat four. Ribbon and Compass both spend a genre row on chrome.
3. Field's win is real but its cost lands on the one class §9.7 works hardest to keep common.
   Not worth it before the highlight even exists.
4. Spine's cascade argument is the best case any of the four made, and it is worth revisiting
   *if* the Filter cascade turns out badly. Recorded here for that reason.
5. But Crest's own source toggle — two hexagon pills side by side — was the weakest thing on
   the page. Two 170 px and 130 px pills spend 312 px saying something a 150 px control can
   say better, and they read as two independent buttons rather than one either/or.

Compass's toggle says it in 150 px and says it *as* an either/or: two diamonds interlocked on
the Top-4 half-step, the chosen one filled accent and lifted in front of the other. That is
§9.1's "exactly one is always selected" drawn rather than asserted.

---

## 13. The source toggle, in detail

The one control here that is not simply a Facet shape with a label on it.

**Geometry.** Two 60 px diamonds (`SHAPE_ENTRY`), the second offset **44 px** — a little over
half a width, echoing `TOP4_TRI_STEP`'s half-a-base interlock without copying it. Labels sit
underneath, 8 px clear, in `T_MICRO`: a diamond's usable interior cannot hold a tracked 10 px
word, which is the whole reason Compass had to put every label below its glyph.

**Selection.** The chosen one fills `ACCENT_BASE`, its label goes `TEXT_PRIMARY`, **and it
comes to the front.** The other sits behind it in `SURFACE_CONTROL` with a `BORDER_W` `LINE`
edge and a `TEXT_SECONDARY` label.

That front-and-back part is the point, and it is worth being clear about why it is not what
§8.3 does. The Top 4 block's z-order **descends with rank and never moves**: the stack is a
picture of a ranking, so its layering is fixed data. Here the layering is *state*. Clicking TV
does not reorder a chart — it changes which of two things the page is showing, and lifting the
chosen diamond over the other is the fastest way to say so. Same interlock, opposite rule.

**The consequence nobody sees coming.** Whichever diamond is in front owns the 16 px overlap,
so **selecting flips the hit areas**: the one just clicked grows, the other shrinks. The
shrunken one measures about 44 px across at its widest — exactly `HIT_MIN`, with no margin
left. Any future change to the 44 px step eats into a hit target, not just into the look.

**Build it as one widget, not two.** §9.1 already says the Movies/TV pair must be a single
state machine rather than two independent handlers, because a click means "switch source" or
"open subcategories" depending on state. The overlap makes that structural rather than merely
advisable: two overlapping `QAbstractButton` children would need `setMask()` to stop the front
one's transparent corners swallowing clicks meant for the back one, plus `raise()` juggling on
every selection change. One `SourceToggle` widget that paints both diamonds, both labels, and
hit-tests by polygon containment has none of those problems and *is* the state machine §9.1
asks for.

---

## 14. Still open after this

The layout settles composition. It does not settle behaviour, and three of these were already
open before it:

1. **What Movies does when clicked while already selected.** TV opens its subcategories.
   Movies has no equivalent, and now that both are diamonds the asymmetry is more visible, not
   less — the two look identical and behave differently.
2. **How a rail scrolls.** Chevrons page, scroll smoothly, or the rail is draggable.
3. **Whether the highlight is inline or an overlay** (§9.7), and the scroll-jump that comes
   with the inline answer.
4. **Adult-hidden has no on-screen expression.** The status line is now a bare count — `412
   MOVIES` — by decision. Nothing on the page says the catalogue is being subtracted from
   until the Hide menu is opened. A first-run user cannot tell. The cheap fix, if it is wanted
   later, is an accent mark on the Hide button whenever any flag is checked.
5. **Window resizing**, same as §10.7 above. The layout is drawn at 1440 × 900 against a
   window minimum of 820 × 520. Explore compresses better than Home does — it has no 606 px
   top-four block — but the header still runs 1360 px wide and does not fold.
6. **Every title on the mockup is invented.**
