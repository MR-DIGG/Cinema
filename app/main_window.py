"""The main window: one frame, its pages, and the swap between them.

It owns almost nothing itself.  ``HomePage`` and ``ExplorePage`` each hold
their own controls and their own layout; what lives here is the
``QStackedWidget``, the settings window's lifetime, and the connections that
move between pages.  ``LAYOUT.md`` §16.0 puts each page class in a module
named for it, which is why ``HomePage`` is no longer defined in this file.
"""

from dataclasses import replace

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtWidgets import (QApplication, QMainWindow, QStackedWidget,
                               QWidget)

from . import log_entry_popup, modify_popup, stills, theme
from .log_page import LogPage
from .explore_page import ExplorePage
from .home_page import WATCHLIST_KEY, HomePage
from .player_page import PlaybackRequest, PlayerPage, PlayerWindow
from .profile import MediaRef
from .person_popup import PersonPopup
from .remote_server import RemoteServer
from .see_all_popup import SeeAllPopup
from .shortcut import Shortcuts
from .startup import StartupRegistration
from .stills import TilePictureQueue
from .tiles import VERSION_SWAP_KEY
from .title_still import ORIGIN_PICKED, TitleStillStore
from .settings_window import SettingsWindow
from .watchlist_add_popup import WatchlistAddPopup
from .window_decoration import warn_once


class MainWindow(QMainWindow):
    def __init__(self, ctx=None):
        super().__init__()
        self.ctx = ctx
        # The one object every window that edits user data shares.  Held here
        # rather than reached through ``ctx`` at each use so there is a single
        # place that answers "which profile is this app running on" -- and so
        # the home page's rails have something to read when they land.
        self.profile = getattr(ctx, "profile", None) if ctx is not None else None
        # The other half of the same arrangement, and for the same reason: two
        # pages read the library, so one place has to answer which one it is.
        self.library = getattr(ctx, "library", None) if ctx is not None else None
        # The third of the same arrangement (§9.7).  Both pages read it, the
        # band asks it questions, and **this window is the only thing that
        # writes it** — §10.4's rule, which is why the mark can repaint from
        # ``tags_changed`` and never from its own click.
        self.tags = getattr(ctx, "tags", None) if ctx is not None else None
        # The fourth, and the first that is per-account: the Log page has to
        # ask the profile which account before it can ask this anything.
        # Films and TV shows are separate logs; ``logs`` is the pair.
        self.logs = getattr(ctx, "logs", None) if ctx is not None else None
        # The fifth (§11.8, §11.9): app-wide, not per account, and this
        # window is the one thing that turns a playback change into a new
        # libVLC instance, because it is the one thing that owns the player.
        self.preferences = (getattr(ctx, "preferences", None)
                            if ctx is not None else None)
        #: The Playback screen changed something while a film was up: the
        #: instance is rebuilt at the next ``play_title``, not under a
        #: running decoder.
        self._vlc_rebuild_pending = False
        #: §18.18 — the player's Share screen row is on: the instance was
        #: built with ``SCREEN_SHARE_ARGS`` over the Playback rows.  For
        #: THIS video only — ``close_player`` and the next ``play_title``
        #: both end it — and never written anywhere.
        self._screen_share = False
        self._settings_window = None
        self._manage_data_window = None
        self._log_popup = None
        #: §18.16 — the log entry panel's second instance, a top-level window
        #: over the video.  The first is a child of this window and the
        #: native video child would paint over it (§18.11's finding); this
        #: one is the chrome's arrangement — a frameless translucent
        #: ``Qt.Tool`` owned by this window — which is the one arrangement
        #: known to composite over libVLC's D3D content.  Built lazily.
        self._player_log_popup = None
        self._modify_popup = None
        self._see_all = None
        self._person = None
        self._see_all_key = ""
        self._add_popup = None
        #: §11.11 — the tray icon, once ``set_tray`` has attached one.  With
        #: a tray the X hides; without one (no notification area, or a test
        #: that has not attached one) it closes, as it always did.
        self.tray = None
        #: Set by ``quit()`` and read by ``closeEvent``: the one thing that
        #: tells a close that means *quit* from one that means *hide*.
        self._quitting = False
        #: The Run entry's registration, handed in by the boot; the Startup
        #: screen's switch is answered through it.
        self.startup = None
        #: Truly's door (``app/truly``) and the strip that says what she did.
        #: Both ``None`` until the boot attaches them — a test never does.
        self.truly = None
        self.truly_strip = None
        #: The two shortcuts (``app/shortcut.py``), handed in by the boot;
        #: the Startup screen's second row is answered through it.
        self.shortcuts = None
        #: The owned windows ``put_away`` hid on the way to the tray, for
        #: ``bring_back`` — empty whenever the window is up.
        self._put_away_windows = []

        self.setWindowTitle(theme.APP_NAME)
        self.resize(theme.MAIN_W, theme.MAIN_H)
        self.setMinimumSize(theme.MAIN_MIN_W, theme.MAIN_MIN_H)
        self.setStyleSheet(f"background: {theme.SURFACE_PAGE};")

        # Explore is a PAGE, not a window: it takes over the main window rather
        # than opening beside it.  One QStackedWidget, home at 0 and Explore at
        # 1, and MainWindow owns the swap — index 2 is reserved for the search
        # results page (``LAYOUT.md`` §9.10) and nothing else may claim it.
        self.pages = QStackedWidget(self)
        self.home_page = HomePage(self)
        self.explore_page = ExplorePage(self)
        self.log_page = LogPage(self)
        self.pages.addWidget(self.home_page)        # 0
        self.pages.addWidget(self.explore_page)     # 1
        # §17 asked for index 4, with 2 and 3 held for the search-results and
        # person pages.  Those were **reservations, not occupants**, so a third
        # page added lands at 2 — and rather than park two empty widgets to
        # keep a number true, the swaps below address pages **by widget**.  The
        # index then stops being load-bearing and the two reservations survive
        # as what they always were: names in §16.2 that nothing has claimed.
        self.pages.addWidget(self.log_page)         # 2 today, 4 in §17
        # §18 asked for index 5 for the same reservation-respecting reason §17
        # asked for 4; the swaps below address pages by widget, so the player
        # simply lands after the log page and the two §16.2 reservations
        # survive as names.
        self.player_page = PlayerPage(self)
        self.pages.addWidget(self.player_page)      # 3 today, 5 in §18
        self.setCentralWidget(self.pages)
        self.player_page.set_vlc(
            getattr(ctx, "vlc_instance", None) if ctx is not None else None)
        #: The page a play was started from — where Esc and the back diamond
        #: return to (§18.7, §13's "where does back go" row: a one-variable
        #: back stack, not a real one).
        self._play_origin = None
        self.player_page.back_requested.connect(self.close_player)
        # §18.12.  The pop-out's window exists from the start, hidden, and is
        # never destroyed: the page is moved into it and back, and hiding
        # rather than closing keeps its geometry for the next pop-out.  It has
        # no parent — a film should be free to sit BEHIND the home screen.
        self.player_window = PlayerWindow()
        self.player_window.close_requested.connect(self.on_player_window_close)
        self.player_page.pop_toggle_requested.connect(self.toggle_player_pop_out)
        self.player_page.share_toggle_requested.connect(self.set_screen_share)

        # ------------------------------------------------------ §24 pictures
        # Owned here for the reason every other band intent is: this is the one
        # object that holds the profile, the library and the libVLC instance,
        # and the panel writes nothing.
        picture_dir = (self.library.data_dir()
                       if self.library is not None else None)
        self.title_stills = TitleStillStore(picture_dir)
        self.title_stills.open()
        self.picture_queue = TilePictureQueue(self, data_dir=picture_dir)
        self.picture_queue.set_store(self.title_stills)
        self.picture_queue.set_source_for(self.picture_source)
        self.picture_queue.picture_ready.connect(self.on_picture_ready)
        self.player_page.playback_position_changed.connect(
            self.on_playback_position)
        self.player_page.entry_finished.connect(self.on_entry_finished)
        self.player_page.playback_finished.connect(self.on_playback_finished)
        self.player_page.track_chosen.connect(self.on_track_chosen)
        # §18.16 — the chrome's Logged control: the page asks, this window
        # opens the panel over the video.  The page reads the log and the
        # still cache through two callables and never directly.
        self.player_page.log_requested.connect(self.open_log_entry_over_player)
        self.player_page.set_logged_for(self.is_title_logged)
        self.player_page.set_picture_rect_for(self.picture_rect_for_file)
        if self.logs is not None:
            self.logs.log_changed.connect(self.player_page.refresh_logged)

        self.home_page.settings_button.clicked.connect(self.open_settings)
        self.home_page.top4_settings_requested.connect(self.open_top_4_settings)
        self.home_page.explore_requested.connect(self.show_explore)
        self.explore_page.home_requested.connect(self.show_home)
        # ㉞a finally reaches something.  It has been emitted and unheard since
        # the tab was built, which is exactly the shape §17 wanted: the control
        # landed first and the destination arrived later without touching it.
        self.home_page.log_requested.connect(self.show_log)
        self.log_page.home_requested.connect(self.show_home)

        # The two rail-head actions and the resume row's ``+`` (§9.12).  All
        # three end in a watchlist write or a watchlist view, and all three go
        # through this window for §10.4's reason: a page never applies its own
        # edit.
        self.home_page.see_all_requested.connect(self.open_see_all)
        self.home_page.watchlist_add_requested.connect(self.open_watchlist_add)
        self.home_page.resume_add_requested.connect(self.add_to_watchlist)
        self.home_page.rails_refreshed.connect(self.refresh_see_all)
        # The hero's two intents (§8.4, ㊴) finally arrive somewhere.  They
        # carry no payload — the hero shows exactly one title — so the id is
        # read off the block at click time rather than threaded through two
        # signals that would otherwise exist only to carry it.
        self.home_page.resume_requested.connect(self.play_resume_hero)
        self.home_page.start_over_requested.connect(
            self.play_resume_hero_from_start)
        # **Every door that names a title reaches the same slot**, which is
        # the point of routing them here rather than each to its own.  Since
        # 2026-08-25 that slot actually does something: it opens §9.10's band
        # on the page the click happened on.  Explore's search bar, its picker
        # and its full-rail popup arrive through one relay; Home's See All and
        # its Top 4 legend arrive through two more, below.
        self.explore_page.title_chosen.connect(self.show_title)
        self.home_page.title_chosen.connect(self.show_title)

        # The highlight band's SEVEN intents (§9.7).  Both pages relay all
        # seven identically and this window is the only thing that acts on
        # them, because it is the only thing that owns the profile, the libVLC
        # instance and the claims.  The band itself writes nothing.  The last
        # two joined on 2026-08-24 and cost nothing new — the path was already
        # built and already asserted, which is the return on having relayed the
        # first four identically.
        #
        # **Connected BEFORE the setters below, and that order is the fix of
        # 2026-09-05.**  Every ``set_*`` on a page rebuilds its rails and
        # emits ``pictures_wanted`` at once; with this loop after them, the
        # first emit of every run went to no receiver, ``fill_pictures`` never
        # ran for the boot screens, and both pages showed washes — frames
        # already on disk included — until some later write happened to
        # rebuild a rail.  Nothing failed and nothing said so.
        for page in (self.home_page, self.explore_page):
            page.title_watch_requested.connect(self.play_title)
            page.title_start_over_requested.connect(self.play_title_from_start)
            page.watchlist_toggled.connect(self.toggle_watchlist)
            page.person_requested.connect(self.show_person)
            page.title_log_entry_requested.connect(
                self.open_log_entry)
            page.title_tag_toggled.connect(self.set_title_tag)
            page.title_tags_requested.connect(self.open_modify)
            page.pictures_wanted.connect(self.fill_pictures)
            page.title_picture_chosen.connect(self.set_tile_picture)
            page.title_picture_discarded.connect(self.discard_tile_picture)
            page.title_version_requested.connect(self.set_title_version)
        # Explore's full-rail popup resolves its pictures through this window
        # (§24.4, 2026-09-20): the page owns the popup but not the still store,
        # and the function that already does this job for Home's See All is
        # ``see_all_pictures``, whose docstring says why it is the same job.
        # A callable, like every other page seam, so the page never learns
        # the window's type.
        self.explore_page.set_popup_pictures_for(self.see_all_pictures)

        # Data goes in after both pages exist, in one place, so neither page has
        # to cope with being constructed with data and constructed without it.
        # ``set_library`` on each page connects ``library_changed`` itself: the
        # window says who reads what, and the page says what it does about a
        # change.
        self.explore_page.set_library(self.library)
        self.home_page.set_library(self.library)
        self.home_page.set_profile(self.profile)
        self.explore_page.set_profile(self.profile)
        # Ranking "most used" on titles the library still holds needs a way to
        # ask it — one indexed read over the claimed ids, handed in here so
        # neither the tag file nor the library has to import the other.
        if self.tags is not None and self.library is not None:
            self.tags.set_owned_probe(self.library.owned_among)
            # And the other direction — the genre axis reads the household's
            # claims (§20).  Two callables rather than two imports, so
            # neither module knows the other's type and this window stays the
            # only thing that holds both.
            self.library.set_genre_claims(self.tags.genre_claim_pairs)
        if self.library is not None and self.preferences is not None:
            self.library.set_crop_swapped(self.preferences.is_crop_swapped)
        self.explore_page.set_tags(self.tags)
        self.home_page.set_tags(self.tags)
        # The fourth thing both pages read (§19.1a).  Until 2026-08-24 the log
        # reached exactly one place — ``log_page`` below — and the band's
        # ``Logged`` mark on both pages had nothing to ask, so it was hollow
        # over every title in the app.  Two lines, and they come before
        # anything that reads them.
        self.explore_page.set_logs(self.logs)
        self.home_page.set_logs(self.logs)
        self.log_page.set_library(self.library)
        self.log_page.set_profile(self.profile)
        self.log_page.set_logs(self.logs)

        # The libVLC-missing state used to be a subtitle under the home page's
        # wordmark, and Facet deletes both — ``ROUGH_UI_DEVELOPMENT.md`` §10.5
        # says outright that the layout has nowhere to put it.  Until that is
        # decided it goes in the title bar: visible, outside the composition,
        # and obviously not a permanent home for it.
        if ctx is not None and not ctx.vlc_available:
            self.home_page.vlc_notice = "libVLC not detected"
            self.setWindowTitle("%s — %s" % (theme.APP_NAME,
                                             self.home_page.vlc_notice))

        # ------------------------------------------------------ §11.10 remote
        # Built LAST, after every page has its stores: the server answers
        # requests by calling the pages' own methods on this thread, so a
        # page fed after the server came up would answer a remote's first
        # question with nothing.  It listens only when the preference says
        # so; a fresh install is silent on the network until the Remote
        # screen is switched on.
        self.remote_server = RemoteServer(self, self)
        if getattr(self.preferences, "remote_enabled", False):
            self.remote_server.raise_()

    # ------------------------------------------------- the highlight band
    #
    # Three of these seven have nowhere to go yet and say so out loud rather
    # than being left unconnected.  A signal with no receiver is indisting-
    # uishable from a signal that is broken, and §9.7's whole arrangement
    # depends on the path panel → row → page → here being demonstrably intact.

    def toggle_watchlist(self, media_id: str):
        """The band's ``+``, and the loop it needed to close.

        §10.4's rule holds without exception: the window writes, and every
        control that shows the answer repaints when ``profile_changed`` comes
        back — never from its own click.  Flipping the diamond locally is the
        tempting shortcut and it is the exact bug that rule exists to prevent,
        because a write that rolled back would leave a saved-looking control
        over an unsaved file.

        **This method was right and it was only half a loop.**  Until §9.12
        the sole caller of ``WatchlistDiamond.set_on`` was
        ``HighlightPanel.set_content``, which runs when the band OPENS — so on
        Explore, which connected nothing to ``profile_changed``, the write
        happened and nothing on the screen moved.  It looked like it worked on
        Home only because ``refresh_rails`` rebuilds the rows.  Nothing here
        changed to fix it; what changed is that both pages now listen.
        """
        if self.profile is None or not media_id:
            return
        if self.profile.in_watchlist(media_id):
            self.profile.remove_from_watchlist(media_id)
            return
        self.add_to_watchlist(media_id)

    def add_to_watchlist(self, media_id: str):
        """Add, and never toggle.  Three controls reach this.

        ``toggle_watchlist`` is the band's diamond, which answers "is it
        saved" as well as "save it".  The resume row's ``+`` and the add
        popup's suggestion row both mean **add** and nothing else, and routing
        them through the toggle would make either of them silently REMOVE a
        title that was already on the list.  Two behaviours, two methods —
        ``AddDiamondButton`` and ``WatchlistDiamond`` are the same split one
        layer up (§16.9).

        ``add_to_watchlist`` refuses an id already on the list and returns
        False, so a second press is harmless rather than destructive.
        """
        if self.profile is None or not media_id:
            return
        item = self.library.hydrate(MediaRef(media_id=media_id)) \
            if self.library is not None else None
        self.profile.add_to_watchlist(MediaRef(
            media_id=media_id,
            media_title=getattr(item, "title_text", "") or "",
            wash_index=getattr(item, "wash_index", 0) or 0))

    def remove_from_watchlist(self, media_id: str):
        """The See All popup's remove mode.  No confirm, by decision (§9.12).

        §11.6 spends ``ConfirmPanel`` on Close App and on what nothing can
        rebuild; a watchlist entry is one search away from being re-added,
        which is what ``WatchlistAddPopup`` is for.
        """
        if self.profile is None or not media_id:
            return
        self.profile.remove_from_watchlist(media_id)

    # ------------------------------------------------------- the rail popups
    def open_see_all(self, rail_key: str):
        """A rail unrolled, over whichever page is showing (§9.12).

        **Nothing is hidden here** — the user's call, 2026-09-17.  The list is
        ``HomePage.see_all_items``: the profile's list before the home rails'
        unconditional Adult rule, cut from the same hydrate the row is, so the
        two surfaces still cannot describe a title differently — the popup only
        holds more of them.
        """
        row = self.home_page.rail_row(rail_key)
        if row is None:
            return
        if self._see_all is None:
            self._see_all = SeeAllPopup(self)
            self._see_all.closed.connect(self.close_see_all)
            self._see_all.title_chosen.connect(self.show_title)
            self._see_all.remove_requested.connect(self.remove_from_watchlist)
        self._see_all_key = rail_key
        self._see_all.setGeometry(self.rect())
        items = self.home_page.see_all_items(rail_key)
        self._see_all.open_on(
            self.home_page.rail_title(rail_key), items,
            self.home_page.watchlist_ids(),
            self.home_page.see_all_progress_values(rail_key),
            removable=rail_key == WATCHLIST_KEY,
            picture_views=self.see_all_pictures(row, items))
        self._see_all.show()
        self._see_all.raise_()
        self._see_all.setFocus()

    def refresh_see_all(self):
        """Repaint the open popup from the file — §10.4, again.

        A removal closes the grid up by one and the count ticks down, and both
        come from ``profile_changed`` rather than from the press.  The rail
        underneath has already been rebuilt by the time this runs, so the
        popup is once more showing exactly what the row holds.
        """
        popup = self._see_all
        if popup is None or not popup.isVisible():
            return
        row = self.home_page.rail_row(self._see_all_key)
        if row is None:
            return
        items = self.home_page.see_all_items(self._see_all_key)
        popup.set_items(items, self.home_page.watchlist_ids(),
                        self.home_page.see_all_progress_values(
                            self._see_all_key),
                        self.see_all_pictures(row, items))

    def see_all_pictures(self, row, items) -> dict:
        """The rail's own pictures, plus the ones only the popup needs.

        A title the rail draws keeps the ROW's picture, so the two surfaces
        cannot show one title two ways (§9.12).  A title the rail hid was never
        in ``HomePage.picture_media_ids``, so nothing has looked its picture up
        or queued it: that is done here, and a frame still to be cut reaches
        the open grid through ``_picture_grids`` like any other.

        **Public since 2026-09-20, because it gained a third caller through a
        seam.**  Explore's full-rail popup has the identical problem in its
        capped case — a grid holding titles no rail on the page draws, so
        nothing has resolved or queued them — and the page cannot solve it
        itself, because the store is this window's (§24.4).  It is handed this
        method through ``ExplorePage.set_popup_pictures_for``, and a page must
        not call a window's underscore method: the underscore says *nobody
        outside reads this*, and now something does.  The behaviour did not
        change; for Explore, the pathless titles land ahead of the page's
        pending and a landing frame reaches that grid through the page's own
        ``apply_picture`` rather than through ``_picture_grids``.
        """
        views = dict(row.pictures())
        on_rail = {getattr(i, "media_id", "") for i in row.items()}
        popup_only = [m for m in (getattr(i, "media_id", "") for i in items)
                      if m and m not in on_rail]
        if popup_only:
            found = self.picture_views(popup_only)
            views.update(found)
            missing = [m for m in popup_only if m not in found]
            if missing:
                # Ahead of what the page had waiting, not instead of it —
                # ``submit`` replaces, as ``show_person`` found.
                self.picture_queue.submit(
                    missing + [m for m in self.picture_queue.pending()
                               if m not in missing])
        return views

    def close_see_all(self):
        if self._see_all is not None:
            self._see_all.hide()

    def open_watchlist_add(self):
        """``ADD TITLE +`` — the bar, and the panel it drops (§9.12)."""
        if self._add_popup is None:
            self._add_popup = WatchlistAddPopup(self)
            self._add_popup.closed.connect(self.close_watchlist_add)
            self._add_popup.add_requested.connect(self.add_to_watchlist)
            self._add_popup.query_changed.connect(self.suggest_for_add)
            if self.profile is not None:
                self.profile.profile_changed.connect(self.refresh_watchlist_add)
        self._add_popup.setGeometry(self.rect())
        self._add_popup.show()
        self._add_popup.raise_()
        self._add_popup.open_on(len(self.home_page.watchlist_ids()))

    def suggest_for_add(self, text: str):
        """Offer owned titles — and let the PAGE say which of them it hides.

        The scope argument is §9.9's (a watchlist add is not a browse, so no
        page state applies) and the Adult exclusion is the home page's own,
        which is why this asks ``HomePage`` rather than the library directly:
        that page removes Adult titles from both rails unconditionally and
        offers no way to bring one back, so a bar that could add one would be
        writing a title the rail then refuses to draw.  The limitation the
        whole field inherits — owned titles only — is recorded in
        ``watchlist_add_popup``'s own docstring and is not small.
        """
        if self._add_popup is None:
            return
        self._add_popup.set_items(self.home_page.suggest_for_watchlist(text),
                                  self.logged_ids())

    def logged_ids(self) -> frozenset:
        """Which owned titles the live account has already written about.

        ``logged_library_ids`` and not ``is_logged``, because this is asked
        about a whole panel of rows at once rather than about one title — the
        same set-versus-callable split ``TileRow.set_watchlist`` records, and
        the reason Decision 1 gave the two questions two names (§19.1).
        """
        if self.logs is None or self.profile is None:
            return frozenset()
        return self.logs.logged_library_ids(self.profile.live_account_id())

    def refresh_watchlist_add(self):
        """The count is the feedback, and it is read off the file."""
        if self._add_popup is not None and self._add_popup.isVisible():
            self._add_popup.set_count(len(self.home_page.watchlist_ids()))

    def close_watchlist_add(self):
        if self._add_popup is not None:
            self._add_popup.hide()

    def show_title(self, media_id: str):
        """One title, from any of five doors — §9.10, decided 2026-08-25.

        **There is no third page, and index 2 stays reserved for something
        else.**  §9.10 asked whether it should be a title page or a results
        page; the band already describes one title completely and does not
        depend on being inside a `TileRow`, which the section had recorded as
        a consequence without collecting it.  A page would have been a second
        thing doing the same job less well.

        **The band is raised by the page the click happened on**, which is why
        this routes rather than owning a band of its own.  A See All click on
        Home that jumped to Explore would be navigation nobody asked for, and
        a band on a window rather than on a page would have to float over
        whichever page was underneath.  Both pages relay the seven intents
        identically already (§9.7), so this is the same wiring twice and
        neither page gains a special case for a *tile* click, which is what
        that rule actually forbids.

        A popup is closed first: it is modal over the page whose band is about
        to open, so leaving it up would hide the answer behind the question.
        """
        page = self.pages.currentWidget()
        if page is self.home_page:
            self.close_see_all()
            self.home_page.show_title(media_id)
        elif page is self.explore_page:
            self.explore_page.show_title(media_id)

    def set_title_tag(self, media_id: str, tag_name: str, value: bool):
        """The sixth intent, and the second one that is fully wired.

        **The library's own answer is read here and passed down**, because that
        is what makes a claim a *disagreement*: ``UserTags`` writes a row only
        when the household differs from ``matched_title``, and deletes it when
        they agree again.  Only this window holds both objects, so only this
        window can ask.  A plain tag has no column behind it and the library's
        answer is False by definition.
        """
        if self.tags is None or not media_id or not tag_name:
            return
        column = self.tags.shadow_column(tag_name)
        library_value = False
        if column and self.library is not None:
            library_value = self.library.title_flag(media_id, column)
        self.tags.set_claim(media_id, tag_name, value, library_value)

    def open_modify(self, media_id: str):
        """Raise the vocabulary over whichever page is showing — §9.7's More…

        The seventh intent, and it takes the path the other six take.  Built on
        first use like the log popup, and for the same reason: a modal nobody
        has opened should not cost a widget tree.
        """
        if self.tags is None:
            return
        if self._modify_popup is None:
            self._modify_popup = modify_popup.ModifyPopup(self)
            self._modify_popup.closed.connect(self.close_modify)
            self._modify_popup.tag_toggled.connect(self.set_title_tag)
            self._modify_popup.tag_created.connect(self.create_title_tag)
            self._modify_popup.query_changed.connect(
                lambda _text: self.refresh_modify())
            self.tags.tags_changed.connect(
                lambda _tag: self.refresh_modify())
        item = (self.library.hydrate(MediaRef(media_id=media_id))
                if self.library is not None else None)
        self._modify_popup.setGeometry(self.rect())
        self._modify_popup.open_on(
            media_id, getattr(item, "title_text", "") or media_id,
            modify_popup.rows_for(self.tags, media_id, ""),
            len(self.tags.claims(media_id)))
        self._modify_popup.show()
        self._modify_popup.raise_()
        self._modify_popup.setFocus()

    def refresh_modify(self):
        """Repaint the popup from the file — never from its own click."""
        popup = self._modify_popup
        if popup is None or not popup.isVisible() or self.tags is None:
            return
        media_id = popup.media_id()
        popup.set_rows(modify_popup.rows_for(self.tags, media_id,
                                             popup.query()),
                       len(self.tags.claims(media_id)))

    def create_title_tag(self, media_id: str, label: str):
        """Name a word and apply it in one gesture — nobody creates a tag in
        order not to use it."""
        if self.tags is None:
            return
        name = self.tags.create_tag(label)
        if name:
            self.set_title_tag(media_id, name, True)

    def close_modify(self):
        if self._modify_popup is not None:
            self._modify_popup.hide()

    def play_title(self, media_id: str, copy=None):
        """Open the player on one title — §18.

        ``copy`` is the format bubble's selection, and it is honoured exactly:
        its ``file_ids`` narrow ``Library.play_entries`` to that encode, which
        is what makes the version played the version selected.  ``None`` — the
        resume hero, which has no bubble — plays the **most capable** copy,
        ``TitleDetail.copies``' own leading answer, except when the resume
        point names a file: the copy you paused is the copy that resumes.

        The starting point: a series resumes the exact episode the profile's
        ``resume`` names and starts at the lowest-numbered owned episode when
        it names none (TEMP_CARRYOVER §3's determinism, one level up); a film
        carries its position across copies, because the position is into the
        *film*.  No ``ATTACH`` anywhere — ``play_entries`` reads the two files
        the way ``still_source`` always has.
        """
        if self.library is None or not media_id:
            return
        file_ids = tuple(getattr(copy, "file_ids", ()) or ())
        resume_file_id = (self.profile.resume_file_id(media_id)
                         if self.profile is not None else None)
        detail = self.library.detail(media_id)
        if not file_ids and detail is not None:
            if self.profile is not None:
                detail = replace(detail, chosen_version=
                                 self.profile.version_choice(media_id))
            # The paused copy wins over the capable one — but only when it
            # is still one the title owns (``TitleDetail.copy_to_open``).
            file_ids = tuple(getattr(detail.copy_to_open(resume_file_id),
                                     "file_ids", ()) or ())
        # §9.7d: paused in one version, playing another — the same episode,
        # so the position carries across to this version's file.
        paused_file_id = resume_file_id
        if detail is not None:
            resume_file_id = detail.file_in(resume_file_id, file_ids)
        entries = self.library.play_entries(media_id, file_ids)
        item = self.library.hydrate(MediaRef(media_id=media_id))
        entry_index = 0
        position_s = 0.0
        # 2026-09-07: the band's picker names the episode (``PlayForm``).
        # When it does, THAT entry opens — resuming only if it is the one
        # the profile's resume is into, at zero otherwise; an episode's
        # position must not leak into a different episode.  A copy or a
        # bare id (the resume hero, See all) names none and the old rule
        # holds: the resumed file, else the lowest owned episode.
        wanted = getattr(copy, "episode_file_id", None)
        if wanted is not None:
            try:
                wanted = int(wanted)
            except (TypeError, ValueError):
                wanted = None
        if wanted is not None and not any(e.file_id == wanted
                                          for e in entries):
            wanted = None
        if entries and self.profile is not None:
            if wanted is not None:
                for i, entry in enumerate(entries):
                    if entry.file_id == wanted:
                        entry_index = i
                        if resume_file_id == wanted:
                            position_s = self.profile.resume_position(
                                media_id)
                        break
            elif resume_file_id is not None:
                for i, entry in enumerate(entries):
                    if entry.file_id == resume_file_id:
                        entry_index = i
                        position_s = self.profile.resume_position(media_id)
                        break
            if position_s == 0.0 and wanted is None and \
                    getattr(item, "media_kind", "movie") != "tv":
                # A film's position survives a copy swap; an episode's must
                # not leak into a different episode.
                position_s = self.profile.resume_position(media_id)
        if entries and resume_file_id != paused_file_id:
            # The two versions are not quite one length.  Never past the end.
            length = entries[entry_index].duration_s
            if length:
                position_s = min(position_s, max(0.0, length - 30.0))
        # The automatic trace (§10.1): watching a title moves it to the front
        # of Recently Watched.  Written before playback rather than after so
        # the home page is already true if the app dies mid-film.
        #
        # **``entries`` joined that condition 2026-08-25.**  Without it a title
        # with nothing playable behind it — a copy Probe marked bad, a drive
        # that is not plugged in — was recorded as watched anyway, and at
        # ``RECENTLY_WATCHED_CAP`` 50 that single press *permanently evicted
        # the oldest real entry*.  The player still opens and still says why it
        # cannot play; what it must not do is leave a trace of something that
        # did not happen.
        if self.profile is not None and item is not None and entries:
            self.profile.record_watched(MediaRef(
                media_id=media_id,
                media_title=getattr(item, "title_text", "") or "",
                wash_index=getattr(item, "wash_index", 0) or 0))
        # §24.  libVLC is about to decode through vmem; an ffmpeg process
        # seeking a different file on the same drive is the worst neighbour it
        # could have.  This is the one place a cut in flight is worth killing.
        self.picture_queue.suspend(True)
        # §18.18 — a different title while the Share screen row is still on
        # (the Remote, a Home press while popped out): it was for the last
        # video.  Ends as a pending rebuild so the block below does the swap.
        self._end_screen_share(rebuild_now=False)
        # §11.9 — a Playback change made while the last film was up lands
        # here, on the next open, with the old player already halted.
        if self._vlc_rebuild_pending:
            self.player_page.halt()
            self._rebuild_vlc()
        # §18.13 — what this account chose on this title last time, if it did.
        track_choices = {}
        if self.profile is not None:
            for which in ("audio", "subtitle"):
                choice = self.profile.track_choice(media_id, which)
                if choice is not None:
                    track_choices[which] = choice
        request = PlaybackRequest(
            media_id=media_id,
            title_text=(getattr(item, "title_text", "") or media_id),
            media_kind=getattr(item, "media_kind", "movie") or "movie",
            entries=entries,
            entry_index=entry_index,
            position_s=position_s,
            meta_text=getattr(item, "meta_text", "") or "",
            track_choices=track_choices)
        if self.player_page.is_popped_out():
            # §18.12: the home screen stays where it is and the film goes to
            # the other window.  No origin is recorded — there is nothing to
            # come back to, because nothing was left.
            self.player_page.open_playback(request)
            self.player_window.show()
            self.player_window.raise_()
            self.player_window.activateWindow()
            self.player_page.setFocus()
            return
        self._play_origin = self.pages.currentWidget()
        self.player_page.open_playback(request)
        self.pages.setCurrentWidget(self.player_page)
        self.player_page.setFocus()

    def play_title_from_start(self, media_id: str, copy=None):
        """The same, after ``UserProfile.clear_resume(media_id)``.  With an
        episode named (``PlayForm.episode_file_id``) ``play_title`` opens
        that one at zero — the pill's episode, not the series' first."""
        if self.profile is not None and media_id:
            self.profile.clear_resume(media_id)
        self.play_title(media_id, copy)

    # ------------------------------------------------------------ the player
    def play_resume_hero(self):
        media_id = self.home_page.resume_block.media_id()
        if media_id:
            self.play_title(media_id)

    def play_resume_hero_from_start(self):
        media_id = self.home_page.resume_block.media_id()
        if media_id:
            self.play_title_from_start(media_id)

    # ---------------------------------------------------------- §24 pictures
    def picture_source(self, media_id: str):
        """Which file a title's picture comes out of.

        ``strip_source`` and **not** ``still_source``: the same call §9.7's
        strip uses, deliberately, so a title cannot show one frame in the rail
        and five out of a different encode when its band opens.  For a series
        that is the episode WATCH would open, which is what ``play_entries``
        already sorts to the front.
        """
        return (self.library.strip_source(media_id)
                if self.library is not None else None)

    def picture_view(self, file_id: int, at_ms: int, focus_x: float = 0.5,
                     focus_y: float = 0.5, zoom: float = 1.0):
        """A record turned into something a tile can paint, or ``None``.

        **``exists`` and not ``stills.readable``.**  That helper decodes the
        JPEG, which is right for a cutter deciding whether to re-cut and wrong
        here: a rail build asks this about up to 180 titles at once, and
        decoding all of them would do exactly the work the tile-sized
        derivative exists to avoid.  A file that will not decode costs nothing
        anyway — ``paint_still`` returns False and the wash is already painted
        underneath it.
        """
        picture_dir = (self.library.data_dir()
                       if self.library is not None else None)
        path = stills.tile_path(int(file_id), float(at_ms) / 1000.0,
                                picture_dir)
        if not path.exists():
            return None
        return stills.StillView(str(path), float(focus_x), float(focus_y),
                                float(zoom))

    def picture_views(self, media_ids) -> dict:
        """``{media_id: StillView}`` for whichever of these have one on disk."""
        out = {}
        if not self.title_stills.is_open():
            return out
        for media_id, row in self.title_stills.records_for(media_ids).items():
            view = self.picture_view(row["still_file_id"], row["still_at_ms"],
                                     row["still_focus_x"], row["still_focus_y"],
                                     row["still_zoom"])
            if view is not None:
                out[media_id] = view
        return out

    def fill_pictures(self, media_ids):
        """A page has rebuilt its rails: paint what exists, queue what does not.

        The page that asked is the only one repainted — ``set_pictures`` hands
        an absent title ``None``, which is what makes *revert to automatic* a
        repaint, and applying one page's answer to the other would therefore
        blank every tile the other page holds.
        """
        page = self.sender()
        views = self.picture_views(media_ids)
        if page is not None and hasattr(page, "apply_pictures"):
            page.apply_pictures(views)
        self.picture_queue.submit([m for m in media_ids if m not in views])

    def on_picture_ready(self, media_id: str, path: str):
        """One title's picture landed.  **One tile repaints, on every page.**

        Not ``fill_pictures``: this is a single title, and the whole point of
        `picture_ready` being a broadcast is that the same film sits in up to
        three of Explore's rows and in Home's watchlist at the same time.
        """
        record = self.title_stills.record(media_id) or {}
        view = stills.StillView(
            str(path), float(record.get("still_focus_x", 0.5)),
            float(record.get("still_focus_y", 0.5)),
            float(record.get("still_zoom", 1.0)))
        self._apply_picture_everywhere(media_id, view)

    def _picture_grids(self):
        """The popup grids that are up — a picture must land on them too.

        The See All and person popups hold ``MediaTile``s of their own, and
        one of them is a modal over the very rail a frame just landed on.  A
        tile behind the scrim that gained its picture while the tile in front
        of it kept the wash would be §9.12's disagreement, on screen at once.

        **Explore's full-rail grid is deliberately NOT listed here.**  That
        popup is the page's, not this window's (``ExplorePage._full_rail``),
        and the page routes ``apply_picture`` to it itself — which every
        ``_apply_picture_everywhere`` already calls.  Listing it here as well
        would hand the same frame to the same grid twice, and until
        2026-09-20 it was in neither place, which is how it opened as washes
        over a rail of frames.  The next grid a window owns goes in this
        tuple; the next grid a page owns goes in that page's ``apply_picture``.
        """
        for popup in (self._see_all, self._person):
            if popup is not None and popup.isVisible():
                yield popup.grid

    def _apply_picture_everywhere(self, media_id: str, view):
        for page in (self.home_page, self.explore_page):
            page.apply_picture(media_id, view)
        for grid in self._picture_grids():
            grid.set_picture_for(media_id, view)

    def set_title_version(self, media_id: str, version_key: str):
        """A version bubble, or the more menu's *Swap crop labels* — §9.7d."""
        if version_key == VERSION_SWAP_KEY:
            if self.preferences is not None:
                self.preferences.toggle_crop_swapped(media_id)
        elif self.profile is not None:
            self.profile.set_version_choice(media_id, version_key)

    def set_tile_picture(self, media_id: str, file_id: int, at_s: float,
                         frame_path: str):
        """*Use as tile picture* — and it costs no ffmpeg.

        The frame is already on disk at 608 px and already cropped through
        ``crop.json``; a tile wants 300.  So this is a decode, a scale and a
        save, and the picture is on every tile of that title before the mouse
        button comes back up.

        Written at ``picked``, which is what stops the sweeper ever replacing
        it.
        """
        picture_dir = (self.library.data_dir()
                       if self.library is not None else None)
        out = stills.tile_path(int(file_id), float(at_s), picture_dir)
        if not out.exists() and not stills.derive_tile(
                frame_path, out, theme.TILE_STILL_CUT_W):
            return
        at_ms = round(float(at_s) * 1000.0)
        self.title_stills.set_picture(media_id, int(file_id), at_ms,
                                      ORIGIN_PICKED)
        self.picture_queue.forget(media_id)
        self.on_picture_ready(media_id, str(out))

    def discard_tile_picture(self, media_id: str, file_id: int, at_s: float):
        """The bin took a frame, so that moment is refused for the tile too.

        **The refusal is recorded here and not in ``strip.json``**, which is
        where the strip's own discard list lives — inside the cache, so
        clearing the cache hands every binned frame back.  A refusal is a
        decision.

        If that moment was the tile's picture, the picture goes with it and the
        title is queued again: leaving a frame the household just threw away on
        a hundred tiles is the one outcome the bin must never produce.
        """
        at_ms = round(float(at_s) * 1000.0)
        self.title_stills.discard(media_id, int(file_id), at_ms)
        record = self.title_stills.record(media_id)
        if record is not None and int(record["still_file_id"]) == int(file_id) \
                and int(record["still_at_ms"]) == at_ms:
            self.title_stills.clear_picture(media_id)
            self._apply_picture_everywhere(media_id, None)
        self.picture_queue.forget(media_id)
        self.picture_queue.submit([media_id])

    def close_player(self):
        """Esc, or the back diamond: back to the page the play came from.

        ``halt()`` first, so the final position is emitted — and therefore
        written — while the player still knows it.  The origin falls back to
        Home for the impossible case where the player is somehow first.
        """
        # §18.16: a panel open over a player that is closing — the film
        # ended under it — goes first, or it stays up over the home page.
        self.close_player_log_entry()
        self.player_page.halt()
        self.picture_queue.suspend(False)
        # §18.18 — the Share screen row was for this video; the next one
        # opens on the Playback rows.  Rebuilt now, with nothing live, the
        # way a Playback change with no film up is.
        self._end_screen_share(rebuild_now=True)
        if self.player_page.is_popped_out():
            # §18.12: every way out of a popped-out player — its X, Esc, the
            # back diamond, the end of the film — is the same way out: the
            # page comes home to the stack, hidden, and the main window is
            # not touched, because it was never left.
            self._pop_player_in(show=False)
            self._play_origin = None
            return
        target = self._play_origin
        self._play_origin = None
        if target is None or target is self.player_page:
            target = self.home_page
        self.pages.setCurrentWidget(target)
        target.setFocus()

    # ------------------------------------------------ §18.12 pop out / in
    def is_player_popped_out(self) -> bool:
        return self.player_page.is_popped_out()

    def toggle_player_pop_out(self):
        if self.player_page.is_popped_out():
            self._pop_player_in(show=True)
        else:
            self._pop_player_out()

    def _pop_player_out(self):
        """The page leaves the stack for ``PlayerWindow``; the main window
        shows the page the play came from.

        The player is stopped and re-opened at the same second across the
        move (``suspend_for_rehome`` / ``resume_after_rehome``): libVLC
        renders into one native window for the life of a ``MediaPlayer`` and
        cannot be handed another, so the episode step's own path is the only
        honest one — a hiccup, not a restart.
        """
        page = self.player_page
        if page.is_popped_out():
            return
        position_s = page.suspend_for_rehome()
        # Sized to the page it is taking over, the first time; after that the
        # window keeps whatever the user made of it.
        if not self.player_window.testAttribute(Qt.WA_Resized):
            self.player_window.resize(page.size())
            self.player_window.move(self.pos() + QPoint(theme.SP_PAGE,
                                                       theme.SP_PAGE))
        # What the main window shows next: the page the play came from —
        # or, for a pop-out asked of a player that is not in front (a closed
        # one, say), whatever is in front already.
        origin = self._play_origin
        self._play_origin = None
        if self.pages.currentWidget() is not page:
            origin = self.pages.currentWidget()
        if origin is None or origin is page:
            origin = self.home_page
        self.pages.removeWidget(page)
        page.setParent(self.player_window)
        self.player_window.set_page(page)
        page.set_popped_out(True)
        page.rehome()
        self.pages.setCurrentWidget(origin)
        self.player_window.show()
        self.player_window.raise_()
        self.player_window.activateWindow()
        page.show()
        page.setFocus()
        page.resume_after_rehome(position_s)

    def _pop_player_in(self, show: bool):
        """The page comes back to the stack.  ``show`` is the Pop in row —
        the main window swaps to the page and the play continues there; the
        ways OUT (``close_player``) bring it home hidden."""
        page = self.player_page
        if not page.is_popped_out():
            return
        position_s = page.suspend_for_rehome() if show else page._position_s
        self.player_window.hide()
        self.player_window.set_page(None)
        self.pages.addWidget(page)
        page.set_popped_out(False)
        page.rehome()
        if not show:
            return
        self._play_origin = self.pages.currentWidget()
        self.pages.setCurrentWidget(page)
        self.raise_()
        self.activateWindow()
        page.setFocus()
        page.resume_after_rehome(position_s)

    def on_player_window_close(self):
        """The pop-out's title-bar X: stop, and come home — the user's call,
        2026-09-05.  A closed window that kept playing somewhere invisible
        would be the worst of the three options on the table."""
        self.close_player()

    def on_playback_position(self, media_id: str, file_id: int,
                             position_s: float):
        """§10.4 again: the page emits, this window writes.  ``file_id`` rides
        along so a series resumes its episode and a film its copy (§18.9)."""
        if self.profile is not None and media_id:
            self.profile.set_resume(media_id, position_s, file_id)

    def on_entry_finished(self, media_id: str, file_id: int):
        """One file played to its end.  A film's resume point clears —
        "watched none of it" and "finished it" are the same absence (§10.1).
        **An episode's moves on** (§18.15): the resume becomes the NEXT owned
        episode at zero seconds, so the next Watch opens the one after the one
        just finished rather than the series' first.  Before this,
        ``clear_resume`` ran for every kind and a series finished to the
        credits reopened on S01E01 — the episode was lost, not just the
        seconds.  The last episode of the list clears like a film.  Written
        HERE, at the end of the file, and not when the player closes: §18.16's
        end row may keep the player open for ten seconds or for an hour, and
        the app may die in either — the profile must already say what is
        next.  The title stays in Recently Watched, which is what a finished
        title looks like there (§8)."""
        if self.profile is not None and media_id:
            following = (self.player_page.next_entry()
                         if self.player_page.media_kind() == "tv" else None)
            if following is not None:
                self.profile.set_resume(media_id, 0.0, following.file_id)
            else:
                self.profile.clear_resume(media_id)

    def on_playback_finished(self, media_id: str, file_id: int):
        """Nothing to offer at the end (§18.17): the player closes back
        to where the play came from.  The resume point was already settled by
        ``on_entry_finished``."""
        self.close_player()

    def on_track_chosen(self, media_id: str, which: str, track_id: int,
                        track_name: str):
        """§18.13: the page chose, this window writes — the same shape as
        ``on_playback_position``."""
        if self.profile is not None and media_id:
            self.profile.set_track_choice(media_id, which, track_id,
                                          track_name)

    def open_log_entry(self, media_id: str):
        """Raise the log entry panel over whichever page is showing.

        The fifth intent, and it takes the same path as the other four: the
        band asks, the page relays, this window acts (§9.7).  The panel is a
        child of the window and not of the page, so it covers the page it was
        opened from and survives a page swap underneath it.

        ✅ **It records, since 2026-08-24** (§19.3).  This method used to read
        nothing about the title: the panel's state came from
        ``log_entry_popup.STUB_HAS_ENTRY`` and its header printed
        ``STUB_LOG_INDEX``'s 128 for every title in the app.  It now reads the
        title's own entry and hands the panel the ordinal it would take if
        there is none.

        **Both reads are guarded**, and that is not defensive habit: every
        other read of either object in this file is guarded, because
        ``self.logs`` is a ``getattr(ctx, "logs", None)`` and a
        hand-built window — which is exactly what ``smoke_test.py``
        constructs — may have neither.  With no log the panel opens in its
        ``NEW`` state and writes nothing, rather than raising.
        """
        if self._log_popup is None:
            self._log_popup = log_entry_popup.LogEntryPopup(self)
            self._log_popup.closed.connect(self.close_log_entry)
        account = (self.profile.live_account_id()
                   if self.profile is not None else "")
        # The title is a **snapshot** the entry keeps for ever (§17.1): the log
        # outlives every rebuild of the library it describes, and an entry that
        # cannot name its own subject is a lost review.  ``open_modify`` reads
        # it the same way, from the same call.
        item = (self.library.hydrate(MediaRef(media_id=media_id))
                if self.library is not None else None)
        log, entry, next_index = self._log_for(account, media_id, item)
        self._log_popup.set_log(log, account)
        self._log_popup.setGeometry(self.rect())
        self._log_popup.show()
        self._log_popup.raise_()
        self._log_popup.open_on(media_id, entry, next_index or 1,
                                title=getattr(item, "title_text", "")
                                or media_id)
        self._log_popup.setFocus()

    def _log_for(self, account: str, media_id: str, item):
        """``(log, entry, next ordinal)`` for one title — the film log or the
        TV log, whichever it is in or belongs in."""
        if self.logs is None or not account:
            return None, None, None
        kind = (self.library.log_kind(item)
                if self.library is not None and item is not None else "")
        log = self.logs.for_title(account, media_id, kind)
        return log, log.entry(account, media_id), log.next_log_index(account)

    def close_log_entry(self):
        if self._log_popup is not None:
            self._log_popup.hide()

    # ------------------------------------------------- §18.16 the end roll
    def is_title_logged(self, media_id: str) -> bool:
        """``HomePage.title_logged``'s answer, for the player's control:
        ``is_logged`` and not ``logged_library_ids`` — truthful per title,
        manual entries included (§19.1)."""
        if self.logs is None or self.profile is None or not media_id:
            return False
        return bool(self.logs.is_logged(self.profile.live_account_id(),
                                        media_id))

    def picture_rect_for_file(self, file_id: int, probe_signature: str):
        """The stored ``crop.json`` rectangle for one file, in source pixels,
        or ``None`` — either for no entry or for "the whole frame is
        picture", which the watch treats the same way: grow it from the
        frames.  Read against the library's data folder, which the page
        does not know."""
        if self.library is None:
            return None
        try:
            found = stills.picture_rect_cached(
                int(file_id), probe_signature or "", self.library.data_dir())
        except Exception:
            return None
        return found.rect if found is not None else None

    def open_log_entry_over_player(self, media_id: str):
        """The player's ``Logged`` control (§18.16): the same panel, over
        the video.  A second instance, because the first is a child of this
        window and the native video would paint over it; this one is a
        top-level window at the page's own screen rectangle, whichever
        window the page is living in.  The chrome is held down while it is
        up — both are windows above this one, and the chrome re-raises on
        every revival."""
        page = self.player_page
        if not media_id or not page.is_open():
            return
        if self._player_log_popup is None:
            popup = log_entry_popup.LogEntryPopup(self)
            # Flags before the first show: the native window is created
            # then, and re-flagging a shown window recreates it (§18.11).
            popup.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint
                                 | Qt.NoDropShadowWindowHint)
            popup.setAttribute(Qt.WA_TranslucentBackground, True)
            popup.closed.connect(self.close_player_log_entry)
            self._player_log_popup = popup
        popup = self._player_log_popup
        account = (self.profile.live_account_id()
                   if self.profile is not None else "")
        item = (self.library.hydrate(MediaRef(media_id=media_id))
                if self.library is not None else None)
        page.hold_chrome(True)
        top_left = page.mapToGlobal(QPoint(0, 0))
        log, entry, next_index = self._log_for(account, media_id, item)
        popup.set_log(log, account)
        popup.setGeometry(top_left.x(), top_left.y(),
                          page.width(), page.height())
        popup.show()
        popup.raise_()
        popup.activateWindow()
        popup.open_on(media_id, entry, next_index or 1,
                      title=getattr(item, "title_text", "") or media_id)
        popup.setFocus()

    def close_player_log_entry(self):
        """Dismissed, or the player is closing under it: the panel goes, the
        chrome comes back, and the keys return to the page — the panel was
        the active window, and the keymap only works while the page's
        window is."""
        popup = self._player_log_popup
        if popup is None or popup.isHidden():
            return
        popup.hide()
        page = self.player_page
        page.hold_chrome(False)
        if page.is_open():
            page.window().activateWindow()
            page.setFocus()

    def resizeEvent(self, event):
        # The panel is a scrim over the whole window, so it has to follow it.
        # The confirm panel does the same inside Settings (§11.6).
        for popup in (self._log_popup, self._modify_popup, self._see_all,
                      self._add_popup, self._person):
            if popup is not None and popup.isVisible():
                popup.setGeometry(self.rect())
        if self.truly_strip is not None and self.truly_strip.isVisible():
            self.truly_strip.place()
        super().resizeEvent(event)

    def show_person(self, nconst: str):
        """§9.11's person popup — every owned title one person worked on.

        **A popup, not a page**, and stack index 3 stays unclaimed with it.
        See ``app/person_popup.py`` for why; the short version is that a page
        made of ``TileRow``s contains a highlight band, a band has a credits
        column, and that column could open a second person — a loop a popup
        cannot form.

        A person the library cannot name opens nothing at all.  That is not an
        error path: it is what a library built before `matched_title_person`
        existed answers for every credit, and a popup with no name and no tiles
        would be a surface saying nothing.
        """
        name, roles, items = ("", (), ())
        if self.library is not None:
            # Explore's Hide → Adult and the household's claims, whichever page
            # the credits row was on — ``ExplorePage.hide_scope`` says why it
            # is that page's mark and not the current page's.  Nothing else in
            # the scope reaches the read: ``Library.person`` takes the adult
            # gate from it and ignores the rest.
            name, roles, items = self.library.person(
                nconst, self.explore_page.hide_scope())
        if not name and not items:
            return
        if self._person is None:
            self._person = PersonPopup(self)
            self._person.closed.connect(self.close_person)
            self._person.title_chosen.connect(self.show_title)
        self._person.setGeometry(self.rect())
        # A person's titles come from the library, not from a row, so nothing
        # has resolved their pictures yet: the window does, and queues the
        # ones with no frame on disk the way ``fill_pictures`` does for a page.
        media_ids = tuple(getattr(i, "media_id", "") or "" for i in items)
        views = self.picture_views(media_ids)
        self._person.open_on(name, roles, items, views)
        # Ahead of what the page had waiting, not instead of it: ``submit``
        # replaces, and the page behind the scrim still wants its rails filled
        # once this closes.
        self.picture_queue.submit(
            [m for m in media_ids if m and m not in views]
            + list(self.picture_queue.pending()))
        self._person.show()
        self._person.raise_()
        self._person.setFocus()

    def close_person(self):
        if self._person is not None:
            self._person.hide()

    # ---------------------------------------------------------------- pages
    def show_log(self):
        self.pages.setCurrentWidget(self.log_page)
        self.log_page.setFocus()

    def show_explore(self):
        self.pages.setCurrentWidget(self.explore_page)
        # Focus goes to the page itself so Escape reaches its key handler
        # without the user having to click something first.
        self.explore_page.setFocus()
        # §24.4: ``submit`` REPLACES the queue with the page on screen's
        # answer, so the page arriving on screen has to give it — the other
        # page's rebuild, whenever it was, emptied Explore's out.  Found
        # 2026-09-05 behind the boot-order fix: with both pages fed at boot,
        # Home's request was simply the last one made.
        self.explore_page.refresh_pictures()

    def show_home(self):
        self.pages.setCurrentWidget(self.home_page)
        self.home_page.setFocus()
        self.home_page.refresh_pictures()

    # ------------------------------------------------------------- settings
    def open_settings(self):
        """Open the settings window, or re-focus it if already open."""
        if self._settings_window is None:
            # The library goes in for the Top 4 picker alone (§11.2): its
            # search field offers owned titles, and the four it holds print
            # their years.  Handed in at construction like the profile, so the
            # window never has to be told twice.
            # The log is the fourth argument, and it is here for one mark: the
            # Top 4 picker's suggestion rows say which titles have already been
            # written about (§19.6).  Handed in at construction like the other
            # three, so the window never has to be told twice.
            self._settings_window = SettingsWindow(self, self.profile,
                                                   self.library,
                                                   self.logs,
                                                   self.preferences)
            self._settings_window.manage_data_requested.connect(
                self.open_manage_data)
            self._settings_window.playback_changed.connect(
                self.on_playback_changed)
            # §11.10.  The screen reports; this window writes the preference
            # and raises or lowers the live server, in that order — a port
            # that will not bind keeps the switch On with a sentence under
            # it, so the next boot tries again rather than forgetting.
            self._settings_window.remote_switched.connect(self.on_remote_switched)
            self._settings_window.remote_revoke_requested.connect(
                self.remote_server.revoke)
            self._settings_window.set_remote(self.remote_server)
            # §11.11.  The same split as the Remote: the screen reports, this
            # window writes the preference and then the registry, and hands
            # the screen what the registry actually holds.  The first report
            # goes in now, so the screen never opens on a guess.
            self._settings_window.startup_switched.connect(
                self.on_startup_switched)
            self._settings_window.startup_screen.set_report(
                self.startup_report())
            self._settings_window.desktop_shortcut_switched.connect(
                self.on_desktop_shortcut_switched)
            self._settings_window.startup_screen.set_shortcut_report(
                self.shortcut_report())
            # Only the confirm panel's Close reaches this — the row raises the
            # panel and nothing else (``LAYOUT.md`` §11.6).
            # ``quit()`` and not ``close()`` (§11.11): with a tray attached a
            # close is a hide, and Close App means the process ends.  ``quit``
            # still goes THROUGH ``closeEvent`` — it is ``close()`` with the
            # flag set — so the resume point is written and libVLC released
            # exactly as before; ``QApplication.quit`` delivers no closeEvent
            # and is never wired here.
            self._settings_window.close_app_requested.connect(self.quit)
        self._settings_window.present()

    def open_top_4_settings(self):
        """Home's ``TOP 4`` label: Settings, straight onto the picker (§8.3).

        **No back stack, and none is needed.**  The screens are a tree, not a
        history — §11.2's left triangle means *up one level* — so arriving at
        the picker from the home page and pressing Back lands on Account
        Settings, the picker's parent, whether or not the user ever saw it.
        That is the right answer for a tree, and it is why a deep link costs
        this window nothing.

        **A pending question keeps its window.**  ``ConfirmPanel`` covers the
        whole settings window, but the main window behind it stays clickable —
        the panel is modal by covering, not by grabbing — so this label CAN be
        pressed while Close App is waiting for an answer.  It raises the window
        and changes nothing: silently cancelling a confirmation because
        something behind it was clicked is how work gets lost.
        """
        self.open_settings()
        window = self._settings_window
        if window is not None and not window.confirm.isVisible():
            window.show_top4()

    # ----------------------------------------------------------- manage data
    def open_manage_data(self):
        """Show Window 4 (``manage_data`` builds it)."""
        self.manage_data().present()

    def manage_data(self):
        """Window 4, parented HERE and never to the settings window.

        §11.4.4: as a child of ``SettingsWindow`` it would be destroyed
        mid-scan the moment the user closed Settings.  Parented to the main
        window, a run survives Settings being closed, reopened and closed
        again.
        """
        if self._manage_data_window is None:
            # Imported at point of use: it pulls in ``LocalDataJob`` and
            # ``OnlineDataJob``, and nothing should pay for two QProcess
            # parents just to open the home page.
            from .manage_data_window import ManageDataWindow
            self._manage_data_window = ManageDataWindow(
                self, preferences=self.preferences,
                backup_note=(getattr(self.ctx, "backup_note", "")
                             if self.ctx is not None else ""))
            # The window does not know Explore exists, and must not (§11.4.5).
            # The main window is what joins them.
            self._manage_data_window.library_changed.connect(
                self.on_library_changed)
        return self._manage_data_window

    # ------------------------------------------------------------ Truly
    def set_truly(self, server):
        """Attach Truly's server (``app/truly``).  What she changes is said
        on a strip along the bottom of this window."""
        from .truly import TrulyStrip
        self.truly = server
        self.truly_strip = TrulyStrip(self)
        self.truly_strip.refresh_requested.connect(self.refresh_after_truly)
        server.changed.connect(self.on_truly_changed)

    def on_truly_changed(self, message: str, needs_refresh: bool):
        if self.truly_strip is not None:
            self.truly_strip.add(message, needs_refresh)

    def refresh_after_truly(self):
        """The strip's *Refresh*: re-read the library Truly's job rebuilt."""
        if self.library is not None:
            self.library.reload()

    # ------------------------------------------------- §11.10 the remote
    def on_remote_switched(self, enabled: bool):
        if self.preferences is not None:
            self.preferences.set_remote_enabled(enabled)
        if enabled:
            self.remote_server.raise_()
        else:
            self.remote_server.lower()

    # ------------------------------------- §11.11 the tray, and the startup
    def set_tray(self, tray):
        """Attach the tray icon and, with it, change what a close means.

        ``setQuitOnLastWindowClosed(False)`` is the load-bearing line.  With
        a tray the app's life is explicit: hiding the window is not closing
        it, and Quit from the tray menu has to work while the window is
        hidden — a hidden window's close is not a *last window closed*, and
        Qt's automatic quit was only ever right for an app whose windows were
        its whole existence.  ``closeEvent`` ends the process itself, on
        purpose, when ``quit()`` asked it to.
        """
        self.tray = tray
        tray.show_requested.connect(self.present)
        tray.quit_requested.connect(self.quit)
        tray.start()
        QApplication.instance().setQuitOnLastWindowClosed(False)

    def set_startup(self, registration):
        """The boot's ``StartupRegistration``; the Startup screen's switch is
        answered through it."""
        self.startup = registration

    def startup_report(self):
        """What the Run entry holds now — read, never remembered.  Off
        Windows, or built by hand without a registration, the read says
        there is nothing to register and the screen prints that."""
        registration = (self.startup if self.startup is not None
                        else StartupRegistration(None))
        return registration.read()

    def set_shortcuts(self, shortcuts):
        """The boot's ``Shortcuts``; the Startup screen's Desktop shortcut
        row is answered through it."""
        self.shortcuts = shortcuts

    def shortcut_report(self):
        """What the two shortcuts hold now — read, never remembered, on
        ``startup_report``'s terms."""
        shortcuts = (self.shortcuts if self.shortcuts is not None
                     else Shortcuts(None))
        return shortcuts.read()

    def on_desktop_shortcut_switched(self, enabled: bool):
        """The Startup screen's second row (§11.11): the preference, then the
        desktop shortcut written or removed, then the screen told what the
        two shortcuts now hold.  ``on_startup_switched``'s shape, and the
        preference is written first for its reason."""
        if self.preferences is not None:
            self.preferences.set_desktop_shortcut_enabled(enabled)
        if self.shortcuts is not None:
            report = self.shortcuts.set_desktop(enabled)
        else:
            report = Shortcuts(None).read()
        if self._settings_window is not None:
            self._settings_window.startup_screen.set_shortcut_report(report)
        warn_once("desktop shortcut could not be written", report)

    def present(self):
        """Bring the window up: the tray icon's click, the tray menu's Open,
        and a second launch all land here.

        Windows' focus-stealing prevention may answer ``activateWindow`` with
        a flashing taskbar button rather than focus when another app has
        the foreground.  That is the OS's rule — a window may not take focus
        from what the user is typing into — and it is not worked around:
        the window is up, and the flash says where.
        """
        self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        self.bring_back()

    def put_away(self):
        """Hide every window this one owns that is on screen, and remember
        which — the half of hide-to-tray that ``hide()`` does not do.

        ``findChildren`` walks the whole tree because the owned windows are
        not all direct children: Windows 6 and 7 hang off Settings, and the
        Unresolved and Tidy Names windows off Manage Data, and each of those
        stays standing when its parent is hidden for the same reason the
        parent would.  **Hidden, not closed**: a Manage Data window may be
        mid-scan, and the point of hiding to the tray is that nothing stops.
        Two windows are left alone on purpose — the pop-out ``PlayerWindow``,
        which has no parent and is the film the user chose to keep watching,
        and the player's log panel (``_player_log_popup``), which belongs to
        that film when it is popped out and was already closed by
        ``close_player`` when it was not.  Nothing is remembered that was not
        visible, so a window the user had closed does not reappear.
        """
        self._put_away_windows = []
        for window in self.findChildren(QWidget):
            if (window.isWindow() and window.isVisible()
                    and window is not self._player_log_popup):
                window.hide()
                self._put_away_windows.append(window)

    def bring_back(self):
        """Re-show what ``put_away`` hid, in the order it hid them, and
        forget the list.  A window deleted in between (``deleteLater`` on
        a closed one) is skipped rather than raised on."""
        windows, self._put_away_windows = self._put_away_windows, []
        for window in windows:
            try:
                window.show()
            except RuntimeError:                     # pragma: no cover
                pass

    def quit(self):
        """End the process: the tray menu's Quit and Settings → Close App.
        ``close()`` with the flag set, so the close goes through
        ``closeEvent`` — the resume point, the remote server, the pop-out,
        a Tidy Names press — and then past it to the quit."""
        self._quitting = True
        self.close()

    def hides_on_close(self) -> bool:
        """Whether the next close is a hide: a tray to hide to, no ``quit()``
        asked for, and **Windows not ending the session**.  At log-off and
        shutdown Qt closes every top-level window, and a close that answers
        *ignored* is reported to Windows as "this app is preventing
        shutdown" — a background app that started at sign-in would then
        block every sign-out.  So a session end is a quit whatever the tray
        says: the resume point is written and the process goes."""
        if self.tray is None or self._quitting:
            return False
        app = QApplication.instance()
        return not (app is not None and app.isSavingSession())

    def on_startup_switched(self, enabled: bool):
        """The Startup screen's switch (§11.11): the preference first, then
        the registry, then the screen is told what the registry now holds.
        The preference is written whether or not the registry takes it, for
        ``set_remote_enabled``'s reason — a refused write keeps the switch On
        with the sentence under it, and the next boot's ``reconcile`` tries
        again."""
        if self.preferences is not None:
            self.preferences.set_startup_enabled(enabled)
        if self.startup is not None:
            report = self.startup.apply(enabled)
        else:
            report = StartupRegistration(None).read()
        if self._settings_window is not None:
            self._settings_window.startup_screen.set_report(report)
        warn_once("startup entry could not be written", report)

    # ------------------------------------------------- §11.9 the engine
    def on_playback_changed(self):
        """The Playback screen wrote a choice.  libVLC takes its arguments at
        ``Instance`` time and never after, so the answer is a NEW instance —
        now, when nothing is playing, or at the next ``play_title`` when
        something is: a decoder is never rebuilt under a running film."""
        if self.player_page.is_live():
            self._vlc_rebuild_pending = True
            return
        self._rebuild_vlc()

    def _rebuild_vlc(self):
        """``loader.make_vlc_instance`` again, with the current choices — and
        the Share screen override when the row is on (§18.18).  The old
        instance is released once the page has let go of it; a rebuild
        that fails leaves the page with NO instance and the title bar with
        the sentence, exactly as a missing libVLC does at boot."""
        from .loader import make_vlc_instance
        from .preferences import SCREEN_SHARE_ARGS
        self._vlc_rebuild_pending = False
        if self.preferences is not None:
            args = self.preferences.vlc_args(screen_share=self._screen_share)
        else:
            args = ["--no-xlib", "--quiet"]
            if self._screen_share:
                args.extend(SCREEN_SHARE_ARGS)
        old = getattr(self.ctx, "vlc_instance", None) if self.ctx else None
        instance, version, error = make_vlc_instance(args)
        self.player_page.set_vlc(instance)
        if self.ctx is not None:
            self.ctx.vlc_instance = instance
            self.ctx.vlc_version = version
            self.ctx.vlc_available = instance is not None
        if old is not None and old is not instance:
            try:
                old.release()
            except Exception:
                pass
        self.setWindowTitle(theme.APP_NAME if instance is not None
                            else "%s — libVLC: %s" % (theme.APP_NAME, error))

    # ------------------------------------------------- §18.18 Share screen
    def set_screen_share(self, on: bool):
        """The More flyout's Share screen row, for the video that is up.

        The one exception to §11.9's "never under a running film": the film
        IS the reason.  The page lets go of its player at the second it is at
        (``suspend_for_engine`` — the position is written on the way, so a
        swap that fails loses nothing), the instance is rebuilt with or
        without ``SCREEN_SHARE_ARGS``, and the same entry re-opens at that
        second with its tracks, rate and volume — the episode step's own
        path, as the pop-out's is.  The chrome, the window and fullscreen are
        not touched: a swap is a hiccup in the picture, not a scene change.
        """
        on = bool(on)
        if on == self._screen_share:
            return
        page = self.player_page
        self._screen_share = on
        if not page.is_live():
            # Nothing playing — the unplayable sentence, say — so nothing to
            # re-open; the next open finds the instance already right.
            self._rebuild_vlc()
            page.set_screen_share(on)
            return
        position_s = page.suspend_for_engine()
        self._rebuild_vlc()
        page.set_screen_share(on)
        page.resume_after_rehome(position_s)

    def _end_screen_share(self, rebuild_now: bool):
        """The row's reach is one video.  ``rebuild_now`` when nothing is
        live (``close_player``); otherwise a pending rebuild for the open
        that is about to happen, which halts and rebuilds in one place."""
        if not self._screen_share:
            return
        self._screen_share = False
        self.player_page.set_screen_share(False)
        if rebuild_now:
            self._rebuild_vlc()
        else:
            self._vlc_rebuild_pending = True

    def on_library_changed(self):
        """A stage finished, so ownership and 4K status may have moved.

        §11.4.5's seam, now plugged in.  This does not tell the pages anything:
        it re-reads the file and lets ``Library.library_changed`` do that, so a
        republish that happens for any other reason reaches them by the same
        path.  The window knows *when*; the pages decide *what*.

        Match publishes by ``os.replace``-ing a new file over the old one, so
        the reload is a genuine re-open of a different file — which is exactly
        why ``Library`` never held the old one open.
        """
        # A job Truly asked for does not reload the library under the
        # person's feet: while the window is up, the strip asks first.
        # Hidden in the tray there is nobody to ask, so it reloads now.
        stage = self.truly.owns_pending_reload() if self.truly else ""
        if stage and self.isVisible() and self.truly_strip is not None:
            self.truly_strip.add("Truly's %s finished. Refresh to see the "
                                 "changes." % stage.capitalize(), True)
            return
        if self.library is not None:
            self.library.reload()

    def closeEvent(self, event):
        """The last chance to write anything, and until 2026-08-25 there was
        none.

        ``PlayerPage.halt()`` — which emits the final position and releases the
        libVLC ``MediaPlayer`` — was reachable only through the back diamond,
        Escape, or the film ending.  So closing the window mid-film (the title
        bar's X, Alt+F4, or Settings → Close App, which was wired straight to
        ``QApplication.quit``) threw the position away and dropped the native
        player without stopping it: watch ninety minutes without pausing, close
        the window, and the next start offers to resume where the *previous*
        session left off.

        Wrapped, because a failure while shutting down must not stop the window
        closing — a program that will not quit is worse than one that forgot
        where you were.

        **With a tray attached, a close that ``quit()`` did not ask for is a
        hide** (§11.11, ``hides_on_close``): the X and Alt+F4 put the window
        in the tray and the process — the Remote server with it — keeps
        running.  A film playing in the page is closed first, through
        ``close_player``, which writes the resume point: the user's
        2026-09-05 rule is that a closed window must not keep playing
        somewhere invisible.  A popped-out film is its own window and is left
        alone — that rule is about a window that closed, and the pop-out has
        not.

        **The windows this one owns go with it** (``put_away``): Settings,
        Manage Data and their children are ``Qt.Window`` children, and hiding
        a parent does NOT hide a child *window* — Qt's ``hideChildren`` skips
        them, and Windows hides an owned window only when its owner is
        minimised, never when it is hidden.  Without this, X on the main
        window left a Settings window standing alone on the desktop with
        nothing behind it.  ``present`` brings them back.
        """
        if self.hides_on_close():
            # Hide to the tray, not a close.
            if self.player_page.is_live() and not self.player_page.is_popped_out():
                self.close_player()
            self.put_away()
            self.hide()
            event.ignore()
            return
        try:
            self.player_page.halt()
        except Exception:                            # pragma: no cover
            pass
        # §11.10 — the listening socket goes first, and no request thread
        # is answered after this line: a remote mid-request gets a closed
        # connection, which is what a Cinéma that has quit looks like.
        try:
            self.remote_server.shutting_down()
        except Exception:                            # pragma: no cover
            pass
        try:
            if self.truly is not None:
                self.truly.close()
        except Exception:                            # pragma: no cover
            pass
        # An independent window does not die with this one, and a hidden
        # ``Qt.Window`` with no parent keeps the process alive — §18.12.
        try:
            self.player_window.hide()
            self.player_window.deleteLater()
        except Exception:                            # pragma: no cover
            pass
        # A Tidy Names press mid-copy (§23b) is the other thing that must
        # finish before the process does — see ``wait_for_press``.  Reached
        # through Manage Data because that window owns it; ``getattr`` at
        # each step because neither window need exist.
        try:
            manage = self._manage_data_window
            tidy = getattr(manage, "tidy_window", None)
            if tidy is not None:
                tidy.wait_for_press()
        except Exception:                            # pragma: no cover
            pass
        super().closeEvent(event)
        # Quitting with a tray: the icon comes down before the process does
        # (Windows leaves a ghost otherwise), and the quit is asked for
        # explicitly — ``set_tray`` turned ``quitOnLastWindowClosed`` off,
        # and a window that was hidden when Quit was chosen fires no
        # ``lastWindowClosed`` anyway.  Next turn, not now: this close has
        # to finish first.
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:                        # pragma: no cover
                pass
            QTimer.singleShot(0, QApplication.instance().quit)

    def center_on_screen(self):
        screen = self.screen()
        if screen is None:
            return
        area = screen.availableGeometry()
        self.move(
            area.center().x() - self.width() // 2,
            area.center().y() - self.height() // 2,
        )
