"""Main working area: sidebar plus the Downloaded / Catalog pages.

The catalog used to be a modal dialog launched from the dashboard toolbar.
Browsing 34 distributions is a primary activity rather than an interruption, so
it is now a page you navigate to and back from without losing your place.
"""
import os
from typing import Callable, List, Optional

from PySide6.QtCore import QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget, QHBoxLayout, QPushButton, QStackedWidget

from src.core.definitions import registry
from src.core.recipe_base import ARM64, X86_64
from src.ui import questions
from src.ui.components import EmptyState
from src.ui.sidebar import Sidebar
from src.ui.dashboard import DashboardView
from src.ui.catalog_view import CatalogView
from src.ui.drive_eject import Ejector
from src.ui.drive_watch import DriveWatch, Seen
from src.ui.editions import for_arch
from src.ui.drop_target import DropPage, files_in, take_as_copy
from src.ui.stall_watch import StallWatch
from src.ui.window_progress import WindowProgress

# How often the sidebar re-reads the drive. A download takes space by the
# second; a drive that is also being written to by something else, or that
# was just unplugged, deserves a look now and then regardless. One that is
# gone is waited for.
POLL_BUSY_MS = 2_000
POLL_IDLE_MS = 30_000


class Workspace(QWidget):
    """`on_change_drive` is called to leave for the choice of a drive, after an
    eject with the sentence to say there."""

    def __init__(self, drive_path: str, on_change_drive: Callable[..., None], parent=None):
        super().__init__(parent)
        self.drive_path = drive_path
        self._on_change_drive = on_change_drive

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.sidebar = Sidebar()
        layout.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)

        self.library = DashboardView(drive_path=drive_path)
        self.catalog = CatalogView(
            on_install=self.library._on_catalog_install_request,
            installed_lookup=self.library.installed_flavors,
            on_cancel=self._cancel,
            on_drive_lookup=self.library.copies_on_drive,
            on_adopt=self.library.adopt_copy,
            free_bytes=self.library.free_as_seen,
            too_large=self.library.is_too_large,
        )
        self.gone = self._build_gone_page()     # also while it is being ejected

        self.stack.addWidget(self.library)
        self.stack.addWidget(self.catalog)
        self.stack.addWidget(self.gone)
        self._page = self.library       # the one shown while the drive is there
        self._drop_page = DropPage(self.stack)
        self.setAcceptDrops(True)

        # Definitions without a single ARM64 image have one catalog.
        self.sidebar.offer(ARM64, any(for_arch(r, ARM64) for r in registry().get_all_recipes()))

        # Wiring
        self.sidebar.navigated.connect(self.go_to)
        self.catalog.arch_changed.connect(lambda _: self._select_page())
        self.sidebar.downloads.clicked.connect(self._show_downloads)
        self.sidebar.change_drive.connect(self._change_drive)
        self.sidebar.eject.connect(self._eject)
        self.library.browse_catalog.connect(lambda: self.go_to("catalog"))
        self.library.drive_changed.connect(self._sync_drive)
        self.library.check_drive.connect(self.refresh_drive)
        for keys, slot in (("F5", self.library.refresh_by_hand),
                           ("Ctrl+F", self._search),
                           ("Ctrl+1", lambda: self._go_by_key("library")),
                           ("Ctrl+2", lambda: self._go_by_key(X86_64)),
                           ("Ctrl+3", lambda: self._go_by_key(ARM64)),
                           ("Ctrl+U", self._update_all_by_key),
                           ("Ctrl+R", lambda: self._press(self.library.btn_check_all))):
            QShortcut(QKeySequence(keys), self, slot)

        # Transfers report back to the catalog so a row shows its own progress.
        self.library.download_started.connect(self.catalog.on_download_started)
        self.library.download_waiting.connect(self.catalog.on_download_waiting)
        self.library.download_progress.connect(self.catalog.on_download_progress)
        self.library.download_ended.connect(self.catalog.on_download_ended)

        # ...and to the sidebar, whose free-space figure they are changing.
        self.library.download_started.connect(self._on_started)
        self.library.download_ended.connect(lambda *_: self._look_at_drive())
        # ...and to whoever is looking elsewhere.
        self.library.queue.progressed.connect(self._show_progress)
        self._window_progress = WindowProgress(self, self.library.queue)
        self.library.verifier.busy_changed.connect(self._window_progress.set_reading)
        self.sidebar.options.parallel_changed.connect(self.library.queue.advance)
        self._poll = QTimer(self)
        self._poll.timeout.connect(self._look_at_drive)
        # Not a child: its threads can outlive this view.
        self._watch = DriveWatch(self.library.inventory_mgr)
        self._watch.seen.connect(self._on_seen)
        # What DriveWatch found when the drive was last sorted; None when it has
        # to be sorted again whatever there is.
        self._strangers = None
        self.library.tidied.connect(lambda: self._look_for_news(just_sorted=True))
        self.library.queue.finished.connect(self._on_round_over)
        self.library.all_stopped.connect(self._on_round_over)
        self.library.look_for_news.connect(self._look_for_news)
        self._stalls = StallWatch(self)

        self._left = False          # for another drive, or for good
        self._ejecting = False
        self._can_eject = False
        # Not a child: its threads can outlive this view.
        self._ejector = Ejector(drive_path)
        self._ejector.offered.connect(self._on_eject_offered)
        self._ejector.ended.connect(self._on_ejected)
        self._ejector.look()

        self._show_page()
        self._sync_drive()

    def _build_gone_page(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        self.gone_panel = EmptyState("Drive not connected", "", "Change Drive",
                                     self._change_drive)
        layout.addWidget(self.gone_panel)
        return page

    # -- navigation -------------------------------------------------------

    def go_to(self, page: str):
        """Show "library", the catalog for a processor, or "catalog": the one
        looked at last."""
        if page in (X86_64, ARM64):
            self.catalog.set_arch(page)
        if page != "library":
            self.catalog.refresh_installed()
        self._page = self.library if page == "library" else self.catalog
        self._select_page()
        self._show_page()

    def _select_page(self):
        self.sidebar.select("library" if self._page is self.library else self.catalog.arch)

    def _show_downloads(self):
        self.go_to("library")
        # Once the page has its size, when it was not the one on screen.
        QTimer.singleShot(0, self.library.show_downloads)

    def _go_by_key(self, page: str):
        if not self.library.away and self.sidebar.offers(page):
            self.go_to(page)

    def _press(self, button: QPushButton) -> bool:
        """Do what a button of the library does, from either page: it is shown
        there what comes of it. False when it cannot be pressed now."""
        if self.library.away or button.isHidden() or not button.isEnabled():
            return False
        if self._page is not self.library:
            self.go_to("library")
        button.click()
        return True

    def _update_all_by_key(self):
        # Whoever presses the button sees the list. The key works from anywhere.
        if self._press(self.library.btn_update_all):
            self._show_downloads()

    def _search(self):
        """In the list that is on screen. A drive with nothing on it has none
        worth searching, so there it is the catalog's."""
        if self.library.away or self._page is self.library and self.library.focus_filter():
            return
        if self._page is not self.catalog:
            self.go_to("catalog")
        self.catalog.search.setFocus()
        self.catalog.search.selectAll()

    def _show_page(self):
        self.stack.setCurrentWidget(self.gone if self.library.away else self._page)
        self._focus_page()

    def showEvent(self, event):
        super().showEvent(event)
        # Otherwise focus lands on the first nav item, whose ring then reads
        # as a second selection.
        self._focus_page()

    def focusNextPrevChild(self, forward: bool) -> bool:
        # Every Tab pressed in here comes by.
        if self.stack.currentWidget() is self.library:
            self.library.chain_tabs()
        return super().focusNextPrevChild(forward)

    def _focus_page(self):
        page = self.stack.currentWidget()
        if page is self.catalog:
            # Arriving to look for something: typing searches.
            self.catalog.search.setFocus()
        elif page is self.library:
            self.library.focus_list()
        else:
            # Not its button: a key meant for the page that was here a moment
            # ago would press it.
            self.gone.setFocus()

    def _cancel(self, recipe, flavor_id: str):
        """Stop a transfer from the row that started it."""
        self.library.cancel_by_flavor(recipe.key, flavor_id)

    # -- files dragged onto the window -------------------------------------

    def dragEnterEvent(self, event):
        if not self.library.away and take_as_copy(event):
            self._drop_page.offer(len(files_in(event.mimeData())), self.library.drive_name())

    def dragMoveEvent(self, event):
        if not self.library.away:
            take_as_copy(event)

    def dragLeaveEvent(self, event):
        self._drop_page.hide()

    def dropEvent(self, event):
        self._drop_page.hide()
        if self.library.away or not take_as_copy(event):
            return
        paths = files_in(event.mimeData())
        # After it: the program they come from waits for the end of this, and
        # there may be something to say about them.
        QTimer.singleShot(0, lambda: self._bring_in(paths))

    def _bring_in(self, paths: List[str]):
        if self.library.away or self._left:
            return
        self.library.add_files(paths)
        self._show_downloads()      # and how far they are

    # -- the drive ---------------------------------------------------------

    def _sync_drive(self):
        self._look_at_drive()
        self.catalog.refresh_installed()

    def refresh_drive(self):
        """Re-read the drive for the sidebar, and pick the next time to."""
        if self._ejecting or self._left:
            return
        self._watch.forget()
        self._show_drive(self.library.inventory_mgr.present())

    def _look_at_drive(self):
        """refresh_drive() without waiting for the drive, while it is written to."""
        if self._ejecting or self._left:
            return
        if self.library.is_writing or any(self.library.active_tasks.values()):
            # No question for the drive, and nothing to press meanwhile.
            self.sidebar.set_eject(self._can_eject and not self.library.away,
                                   bool(self.library.active_tasks))
            self._stalls.run(True)
            self._watch.request(self.library.kept_files())
        else:
            self.refresh_drive()

    def _look_for_news(self, just_sorted: bool = False):
        if not self._ejecting and not self._left:
            self._watch.request(self.library.kept_files(), self.library.names_in_use(), just_sorted)

    def _on_round_over(self, *_):
        # Some of what is on the drive had to be left until now: an ISO of an
        # edition that was being downloaded, or one in a folder further down.
        self._strangers = None
        if not self.library.is_writing:     # else all_stopped follows
            self._look_for_news()

    def _on_seen(self, seen: Seen):
        if self._ejecting or self._left:
            return
        self._show_drive(seen.connected, seen)
        if seen.strangers is not None and self.library.is_writing and not seen.just_sorted:
            # Listed already; sorted when the last download is through.
            if seen.strangers != self._strangers:
                self._strangers = None
        elif seen.strangers is not None:
            changed = seen.strangers != self._strangers and not seen.just_sorted
            self._strangers = seen.strangers
            if changed:
                self.library.refresh()

    def _show_drive(self, connected: bool, seen: Optional[Seen] = None):
        if connected == self.library.away:
            # First, so that nothing is done to it, or asked about it, before
            # the page says how things are.
            self.library.set_away(not connected)
            self._show_page()
            if connected:
                self._ejector.look()    # no answer to be had while it was away
        self.sidebar.set_connected(connected)
        if connected:
            free_gb, total_gb = (self.library.take_drive_info(seen.info) if seen
                                 else self.library.drive_stats())
            reserved_gb = seen.reserved_bytes / 1024 ** 3 if seen else self.library.reserved_gb()
            self.sidebar.set_drive(self.drive_path, free_gb, total_gb, reserved_gb)
            self.library.drive_map.set_drive(total_gb, free_gb, reserved_gb,
                                             self.library.written_gb(seen.sizes if seen else None))
        else:
            self.sidebar.lbl_drive.setFullText(self.drive_path)
            self._explain_gone()
        self._watch.info = self.library.drive_info if connected else None
        self.sidebar.set_eject(self._can_eject and connected, bool(self.library.active_tasks))
        busy = bool(self.library.active_tasks) or self.library.is_writing
        self._stalls.run(busy)
        interval = POLL_BUSY_MS if busy or not connected else POLL_IDLE_MS
        if self._poll.interval() != interval or not self._poll.isActive():
            self._poll.start(interval)

    def _on_started(self, *_):
        if not self.library.is_queueing:        # or it is looked at after the last
            self._look_at_drive()

    def _show_progress(self):
        if not self.library.away:
            self.sidebar.downloads.follow(self.library.queue)

    def _explain_gone(self):
        path = self.drive_path
        text = f"Plug {path} back in and this page goes away by itself, or choose another drive."
        # A mount point left behind as an empty folder is no drive. On Windows
        # a letter counts as mounted whether or not there is anything behind it.
        if os.path.isdir(path) and os.path.ismount(path):
            text = (f"Another drive is at {path} now. Plug the one that was open back in and "
                    "this page goes away by itself, or choose another.")
        if self.library.interrupted:
            text += (" Downloads that were running are kept. Once it is back, start them again "
                     "with Try Again.")
        self.gone_panel.set_content("Drive not connected", text, "Change Drive",
                                    self._change_drive)

    # -- leaving -----------------------------------------------------------

    def leave(self, yes: str, ask: bool = True) -> bool:
        """Give the drive up, stopping what is downloading. False when the
        user would rather stay. `yes` is the button that leaves."""
        running = len(self.library.running_downloads())
        # With the drive gone they are over already.
        if running and ask and not self.library.away and not self.library.ask_first(
                lambda: self._ask_leave(running, yes)):
            return False
        self._left = True
        self._poll.stop()
        self._watch.close()
        self._stalls.run(False)
        self.library.shutdown()
        return True

    def _ask_leave(self, running: int, yes: str) -> bool:
        library, copies = self.library, len(self.library.running_copies())
        return questions.ask_leave(self, running - copies, copies,
                                   len(library.active_tasks) - running,
                                   library.without_old_iso(), yes, library.from_scratch())

    def _change_drive(self):
        if self.leave("Stop and Change Drive"):
            self._on_change_drive()

    # -- ejecting ----------------------------------------------------------

    def _on_eject_offered(self, offered: bool):
        self._can_eject = offered
        self.refresh_drive()

    def _eject(self):
        if self._ejecting or self.library.active_tasks:
            return
        self._ejecting = True
        self._poll.stop()
        quiet = self.library.let_go()
        self.gone_panel.set_content(
            f"Ejecting {self.library.drive_name()}…",
            "Unsaved data is being written to the drive, which can take a few minutes. "
            "Leave it plugged in until VEIM says so.")
        self._show_page()
        self.sidebar.set_ejecting(True)
        self._ejector.start([*quiet, self._watch.close()])

    def _on_ejected(self, problem: str):
        self._ejecting = False
        name = self.library.drive_name()
        if not problem or not self.library.inventory_mgr.present():
            # Its letter can stay for a moment after the system has let go of
            # it. And also when the drive could not be switched off: everything
            # is written then, and there is nothing left to go back to.
            self.leave("")
            self._on_change_drive(problem or f"You can unplug {name} now.")
            return
        self.sidebar.set_ejecting(False, problem)
        self._watch.reopen()
        self.refresh_drive()
