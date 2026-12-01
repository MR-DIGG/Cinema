# TEMP_CARRYOVER.md

**Delete this file when the four sections below are all ✅ and their contents have
moved into `LAYOUT.md`.** It exists to carry unfinished design across sessions, and it
is the only thing in this project that may live outside `LAYOUT.md`.

> **§0 says LAYOUT.md is the only document.** This file breaks that rule on the user's
> explicit instruction (2026-08-24) and is temporary by construction. Nothing here is a
> second source of truth: every item is a **gap** in §9.7 plus the decision that closes
> it. When a gap is filled, the decision moves into §9.7 and the item is struck here.
> **Do not let this file accumulate anything that is not a gap.**

**State when this was written:** `smoke_test.py` = **748/748 passing**. The highlight
band is built and running (§9.7). What follows is what it does *not* do.

---

## 0. The five decisions taken 2026-08-24

Recorded first because four of the sections below depend on them.

| # | Question | Answer |
|---|---|---|
| 1 | Does the episode picker show the episode's **name**? | **Yes.** See §3. |
| 2 | Does the episode selection survive the band closing? | **No.** It resets every open. See §3. |
| 3 | What does an **unowned** title look like? | **There are no unowned titles.** They are not drawn anywhere. See §5. |
| 4 | How many credits rows, and which? | **Four, all people.** Language leaves the column. See §2. |
| 5 | Where does language go instead? | The meta line, last, where it elides first. See §2. |

---

## 1. The still strip — the five frames

**The backend landed after this gap was first written, and it was built from §9.7's
spec.** `app/stills.py` exists and names the band's strip as one of its three callers.
It already has:

| | |
|---|---|
| `find_ffmpeg(data_dir)` · `FfmpegMissing` | with an `INSTALL_HINT` fit to show a user |
| `strip_path(file_id, slot)` | **`{file_id}/1.jpg … 5.jpg`** — the exact cache convention below, already implemented |
| `picture_rect_cached` · `settle_crop` | letterbox detection, cached in `crop.json`, shared by every cutter |
| `StillCutter` | one exact frame, async, `QProcess` on the GUI thread, `RUN_TIMEOUT_MS` 20 s, killable |
| `pixmap_for` | a bounded `QPixmap` cache |

**So the machinery is done. What is missing is a caller.** Two specific things:

1. **`StillCutter` deliberately does *not* do `thumbnail=200`.** Its docstring says so:
   it obeys the timestamp because the Top 4's user chose that timestamp, and moving to a
   more photogenic neighbour would answer a question nobody asked. **The strip is the
   opposite case** — *the app* chose the mark, so it wants the best frame in a window.
   That needs a `thumbnail=200` mode on `StillCutter`, or a sibling cutter beside it.
2. **Nothing picks the five timestamps, runs five cuts, or hands the results to the
   widget.** `set_stills()` still has exactly one caller — `set_stills(())` in
   `HighlightPanel.set_content`, with the comment *"build item 19 fills this"*. Until
   that changes, `StillStrip`'s segment painting, its five 56 × `HIT_MIN` hit columns and
   its `still_selected(int)` signal are **live code that has never run**.

### The five cut points

**15 · 30 · 45 · 60 · 75 %** of the running time. Both ends are cut away on purpose:
before 15 % is studio idents, a black hold and opening titles, and one film's logos look
like another's; after 75 % is the third act, where a still is a spoiler shown to someone
who has not decided to watch yet, and past ~90 % it is end credits.

A fixed timestamp lands on a fade or a black frame often enough to matter, so each cut is
the best frame in an **8-second window** from its mark rather than the frame on it —
`-ss` **before** `-i` so it stays a keyframe seek, `-vf "thumbnail=200,scale=608:-1"`,
`-q:v 4`. 608 is 2 × `HL_STILL_W` for a HiDPI display, and `theme.py` §8.14 already
records that the strip cuts at 608 "for a zone that never zooms" — do not let it inherit
`STILL_MAX_W` 2560, which is the Top 4 zoom's number.

Duration comes from `Library.probed_duration_s(media_id)`, which already exists.

### Behaviour

- **Lazy, on first open.** Five seeks and five decodes is one to three seconds on an SSD.
- **While it runs the strip shows the wash and hides the bar** — the state it already
  opens in, so nothing new has to be designed for the wait.
- **When the frames land it swaps to the first and the bar appears with it. One swap, no
  fade.** If the panel closed first, kill the cutter — nobody is waiting for the answer.
- **A segment click is a cut**, exactly like rail paging. No dwell timer, no cross-fade.
  Decided 2026-08-23 and worth keeping decided: there is still no `QPropertyAnimation`,
  `QVariantAnimation` or `QTimeLine` anywhere in `app/`, and this would be the first.
- **Fails to the wash** on: no probed duration · `ffmpeg` absent · the extract errored.
  One still is not a strip, so the bar stays hidden.
- **The strip follows the selected format bubble**, because the cache is keyed by
  `file_id`. Pick the 4K bubble and the frames are the 4K encode's. For a series that
  also makes the episode key itself, with no extra work — see §3.

## 2. The credits column — three of its four rows

**Built:** `CreditRow` in `tiles.py`. 288 × 45, value at `T_BODY` over label at
`T_MICRO`, hover ground rather than a permanent underline, carries an `nconst` and emits
`activated(str)`. `HighlightPanel._rebuild_rows()` builds the list and relays it to
`person_requested`.

**Missing:** anything to put in it. `entries` gets Language appended and then hits a
`🔲` comment. `media_person` and `matched_title_person` do not exist; `title_principals`
and `name` are downloaded into `online_data.db` and `assemble.py` reads neither.

### Decision: the column is people, and only people

Language was filler for an empty column and it has cost a cast row ever since. It moves
to the **end of the meta line**, after the genres, where it elides first — which is the
right hierarchy, because it is the least load-bearing thing on that line. Cap the genres
at **two** to make room (`self.genres[:3]` becomes `[:2]` in `TitleDetail.meta_line`).

```
1982 · 109 MIN · ★ 8.2 · HORROR · SCI-FI · ENGLISH · NORWEGIAN
```

That leaves **four rows for four people.**

### The ordering rule

1. **Directors**, in `person_ordering`.
2. **Cast** — `actor` and `actress` — in `person_ordering`, which is IMDb's billing order.
3. **Writers**, only if slots remain.

Fill to four and stop. A film with two directors shows two directors and two actors.
There is no `+12 more` row because there is nowhere to send it: the person page (§4) is
per-person, not per-title, and inventing a full-credits page to justify a link is the
wrong way round.

### The label under each name

| `person_role` | Label |
|---|---|
| `director` | `DIRECTOR` |
| `writer` | `WRITER` |
| `actor` · `actress` **with** a character | `AS <CHARACTER>` |
| `actor` · `actress` **without** one | `CAST` |
| anything else that reaches a row | the role, uppercased — `COMPOSER`, `CINEMATOGRAPHER` |

### Six edge cases, decided

- **Nobody at all** (no snapshot yet, or a title IMDb has no principals for): the column
  is **empty**. No placeholder, no "no cast listed". An empty column is honest and the
  band still reads.
- **A person credited twice** — a director who also acts — is **one row**, taking the
  higher-priority role. IMDb lists them once per category and a duplicated name in a
  four-row column looks like a bug.
- **`self` and `archive_footage`** are excluded before the fill. They are credits in
  IMDb's sense and not in the useful one.
- **A missing `person_name`** drops the row rather than printing an `nconst`.
- **The character string** is IMDb's JSON-ish array. Take the **first** entry only;
  `["Neo","Thomas Anderson"]` is one row and one name.
- **Elision** is normal, not a failure: 288 px at `T_BODY` holds about 40 characters.

### The tables this needs

```sql
-- online_data.db · DERIVED, built by assemble alongside title_genre
CREATE TABLE media_person (
    tconst           TEXT,
    person_ordering  INTEGER,     -- IMDb billing order
    nconst           TEXT,
    person_role      TEXT,        -- director | writer | actor | actress | …
    person_character TEXT,        -- IMDb's `characters`, FIRST entry only
    PRIMARY KEY (tconst, person_ordering)
) WITHOUT ROWID;

-- matched_data.db · the snapshot, so the band never opens the catalogue
CREATE TABLE matched_title_person (
    tconst           TEXT,
    person_ordering  INTEGER,
    nconst           TEXT,
    person_name      TEXT,        -- denormalised from `name`, like every other
    person_role      TEXT,        --   column Match snapshots
    person_character TEXT,
    PRIMARY KEY (tconst, person_ordering)
) WITHOUT ROWID;

CREATE INDEX ix_matched_person ON matched_title_person (nconst);   -- §9.11
```

**Snapshot ten, show four.** Ten is IMDb's own cap on `title_principals`, so taking all
of them costs nothing and means a later change to the ordering rule — or the person page
— never has to reopen the catalogue.

**Two names that are correctness, not style.**

- **`person_role`, never `category`.** IMDb calls the column `category` and
  `media.category` already means the TV subcategory — `live_action | animated | anime`.
  Two `category` columns holding unrelated vocabularies in databases that get `ATTACH`ed
  together is the collision §16.7 exists to prevent, and this one resolves **silently**:
  it hands actors to a filter that asked for `anime`.
- **`media_person`, never `title_person`.** The derived table beside it is `title_genre`,
  so `title_person` is the obvious name — and it sits one word from the raw
  `title_principals` it is built from, in a file where both answer the same query.

**What it costs the user:** `matched_data.db` is rebuilt from scratch every run, so the
person rows only appear after a **re-run of Match** from Manage Data. Say so in the UI
or in the release note; a feature that needs a button pressed elsewhere and does not say
so reads as broken.

**Write the ordering rule as a pure function and test it first.** `credits_rows(people)
-> list[(name, label, nconst)]` takes the ten snapshotted rows and returns at most four.
It needs no database, and the six edge cases above are six fixtures. That is real,
verifiable progress that does not wait on the pipeline.

---

## 3. The season and episode picker

**Built:** the space, and nothing else. `HL_PICK_X` 1164, `HL_PICK_W` 176,
`HL_PICK_Y` 72 — the bottom 108 of the open zone. `theme.py` carries
`assert LOGGED_H + SP_2XL <= HL_PICK_Y`, so whoever added the `Logged` control to that
zone's top 44 **deliberately preserved this room**. `EP_CELL` 44 and `EP_COLS` 5 exist
and are referenced by nothing but their own assert.

**Missing:** `SeasonDropdown`, `EpisodeGrid`, `season_chosen`, `episode_chosen` — none
of them exist. **This is the worst of the four gaps**, because it is the only one that
leaves a hole in *behaviour* rather than in content: open the band on a series and there
is no way to choose an episode, so `WATCH` has nothing specific to play.

### The two controls

Two `HexButton`s stacked at `HL_PICK_X`, from `HL_PICK_Y` 72:
`SHAPE_ACTION` 48 + `HL_PICK_GAP` 12 + 48 = 108, so the lower one sits exactly level
with `WATCH`.

**No glyph.** Manage Data's four buttons are the precedent, `SEASON 2` and `EPISODE 7`
are already specific, and a downward chevron is the obvious thing to reach for and the
wrong one: **the app already has a chevron**, painted by `IconDiamondButton` at the ends
of every rail, where it means *scroll*. Putting one on a hexagon here would say "this
pages sideways". Opening one marks it `active`, which is what `set_active` is for.

### The episode flyout is a grid, not a list

A 24-episode season as `MENU_ROW_H` rows is 24 × 44 = **1056 px of rows** in a 900 px
window, before the list's own padding. Five `EP_CELL` 44 × 44 cells to a row makes the
same season five rows — 5 × 44 = 220, or 240 with `MENU_PAD[1]` 10 above and below, the
way §8.9 measures the suggestion panel — and a cell is `HIT_MIN` square in **both**
directions without trying.

Width is `EP_COLS` 5 × 44 + `MENU_PAD[0]` 22 either side = **264**, near
`MENU_W_FILTER`'s 210, drawn in the same chamfered `panel()`. The selected episode takes
the flyouts' own `MARK_SIZE` 14 diamond behind the numeral, numeral in
`TEXT_ON_ACCENT`.

**Episodes you do not own are drawn disabled** — `LINE_TRACK` and `TEXT_TERTIARY`, the
treatment `HexButton` already has — so the gaps in a season become visible, which
nothing else in the app shows you. The season flyout is an ordinary short list and needs
nothing new.

### Decision 1 — the episode name is shown

`matched_title_file.episode_tconst` exists and the catalogue's raw `title` table holds
episode titles: `tvEpisode` rows are excluded from `media`, **not** from `title`. So
Match can snapshot them:

```sql
ALTER TABLE matched_title_file ADD COLUMN episode_title TEXT;
-- filled at match/write time from  title.primary_title  WHERE tconst = episode_tconst
```

It does **not** go on the 176 px pill — that stays `EPISODE 7`. It goes at the **head of
the meta line**, because for a series the thing you are about to watch is the episode,
not the show:

```
S2 E7 · NEGRO Y AZUL · 2008–2013 · 5 SEASONS · 62 EPISODES · ★ 9.5 · CRIME
```

and elides from the right like everything else on that line. No episode title snapshotted
(older library, or IMDb has none) → `S2 E7` alone, and the line is still correct.

### Decision 2 — the selection does not carry over

It resets every time the band opens, to **the lowest-numbered owned episode of the
lowest owned season**. Panel-local, forgotten on close, never written anywhere.

That keeps it out of `UserProfile`, which is the point: remembering it would make it
profile data, with a `profiles.json` migration and a per-account lifetime, for a
convenience nobody asked for. Deterministic beats sticky here — you always know what
`WATCH` will play without reading the pill.

**Consequence for §1:** because selection resets, the stills for a series are
deterministic per open, and the `file_id` cache key handles episodes with no extra work.

### Still open in the picker

- **Does the season flyout list seasons you do not own, disabled**, the way the episode
  grid lists episodes? It would need a season list `matched_data.db` does not carry.
  Recommend **no** until it does — an incomplete disabled list is worse than none.

---

## 4. The person page

**Built:** the entire path, into nothing. `CreditRow.activated(nconst)` →
`HighlightPanel.person_requested` → both pages relay it → `MainWindow.show_person()`,
which is an empty stub with a docstring.

**Missing:** `app/person_page.py`. And nothing can emit into the path anyway until §2
lands.

`PersonPage` at **stack index 3** — index 2 stays reserved for whatever §9.10 turns out
to be, and nothing may take it in passing. It reuses `TileRow`, so it is a page of rails
and a corner Home button rather than new machinery — and the highlight band works inside
it for free, which is the whole argument for building it this way.

**It carries the cast the band cannot.** Four rows is all 180 px holds, so everyone below
the fourth name has nowhere else to be. That makes this page a consequence of §2 rather
than a nicety beside it.

**Owned titles only**, from `matched_title_person` joined to `matched_title`. A full
filmography means opening `online_data.db`, which nothing outside Manage Data does —
and §9.10 has already measured what that file costs to query without an index on the
column. A person with one owned film gets a one-tile rail, which is correct and must not
be special-cased into a message.

---

## 5. No unowned anything

**Decision (2026-08-24): a title the library does not hold is not drawn.** This closes
§13's "shown, dimmed, or hidden" row — **hidden** — and deletes the band's degraded
state rather than designing it.

### What to change

- `HighlightPanel.paintEvent` — **delete** the `Not in your library` branch.
- `set_content` — `detail is None` should no longer be a state the band renders.
- **The rails must stop producing them.** `Library.hydrate_rail` returns `RailItem`s
  with `owned=False` for a `MediaRef` the library does not recognise; those get filtered
  out before the rail is built.
- `RailItem.owned` then has no reader. Either delete the field or leave it with a comment
  saying what it is for — **do not leave it looking live.**
- `smoke_test.py`'s fixture profile has a watchlist entry called `Not In The Library`
  that exists precisely to exercise this. It becomes a check that the tile is **absent**.
- §8's paragraph calling an unrecognised watchlist `MediaRef` "the ordinary case" is now
  wrong and has to be rewritten in the same turn.

### Why this is not a cost to the watchlist

An earlier draft of this section argued that filtering unowned titles out of the rails
breaks the watchlist, "because a watchlist is for things you do not have yet". **That is
wrong and the correction is worth keeping**, because it is the kind of assumption that
gets imported from other software without being checked.

**A watchlist here is a queue, not a wishlist.** Cinéma plays files on your own disk. You
add a title you own and have not got round to; you do not add a title you hope to acquire,
because there would be nothing to play at the end of it. So an unowned entry in the
watchlist is not a use case being cut off — it is **junk**: a title whose file was moved,
renamed out of Match's reach, or deleted. Drawing it is showing the user a row that cannot
do anything.

Two consequences that follow, and neither is a loss:

- **`ADD TITLE +` is unaffected.** It offers titles from `Library.suggest_titles`, which
  only knows owned ones. It has never been able to add something unowned.
- **The row is not deleted, only undrawn.** `profiles.json` keeps it, so re-acquiring the
  file or re-running Match brings it back by itself. That is the right behaviour for a
  file that went missing and the reason not to prune the profile.

---

## 6. Two things a fresh session gets wrong

**Do not reach for the `ATTACH`.** §3 and §16.7 both say `Library` will one day open
`local_data.db` with the matches attached, and both say it arrives with playback. Two
calls already read that file **without** it — `probed_duration_s` and `_copies` — by
opening a **second short connection** and answering with what they have when the file is
missing or mid-Probe. That is the precedent. The format bubbles were reasoned to be
blocked on the `ATTACH` and were not; §1's duration lookup is not either.

**A control inside a rebuilt container must survive the rebuild it causes.** The band's
own `+` writes the profile → `profile_changed` → `HomePage.refresh_rails` rebuilds both
rails → the band goes with them. `refresh_rails` now reopens by **media id, never by
index**, because adding a title shifts every tile in the watchlist rail along by one.
Anything new that writes from inside the band — a Modify tick, a log entry — has the same
problem and the same fix.

---

## 6a. One defect found while writing this — `theme.py`'s §8 numbering

Read straight out of the file on 2026-08-24. Not fixed here, because this file does not
edit anything:

- **`# 8.14` is used twice** — *the still* (line 665) and *the rail popups* (line 945).
- **`# 8.12` does not exist.**
- **The still block sits out of order**, between §8.9 and §8.10.

§16 is the whole apparatus this project has for "one name per thing", and the design
system's own section numbers are the one place it is not being applied. Renumber the
still block — **8.12** is free and is where it belongs by date — or, if a reader has
already learned it as 8.14, renumber the rail popups instead. Either way, one of them
moves and §3's `theme.py` map is updated in the same turn.

## 7. Where each of these lands in LAYOUT.md when it is done

| Section here | Goes to | Also touch |
|---|---|---|
| §1 stills | §9.7 *The still strip* — flip 🔲 to ✅ | §12 item 19 · §10.3 (the `stills\` folder) |
| §2 credits | §9.7 *The credits column* | §10.2 (both tables) · §16.7 · §16.9 (the two struck names) · §12 item 20 · §13 (close the "how many rows" row) |
| §3 picker | §9.7 *The open zone* | §10.2 (`episode_title`) · §16.3 (`SeasonDropdown`, `EpisodeGrid`) · §12 · §13 (close two rows) |
| §4 person page | §9.11 | §16.2 · §14 · §12 item 21 |
| §5 no unowned | §9.7 · §8 · §13 | `RailItem.owned` in §3 |

**Every one of them updates `LAYOUT.md` in the same turn as the code, and extends
`smoke_test.py`.** §0 is not optional and this file is not an exemption from it.
