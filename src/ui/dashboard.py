"""Installed-ISO library: the page, its rows and what they do to the drive.

What is downloaded onto it is in transfers.py.
"""
import os
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QScrollArea, QMessageBox, QDialog,
    QInputDialog, QLineEdit
)
from PySide6.QtCore import Qt, Signal, QObject, QTimer
from PySide6.QtGui import QGuiApplication

from src.core import app_update, definitions
from src.core.inventory import (
    MANAGED_DIRNAME, SETTLE_SECONDS, InventoryManager, InventoryItem, Tidied, UnmanagedImage)
from src.core.drive import DriveDetector, DriveInfo
from src.core.definitions import registry
from src.core.recipe_base import DistroRecipe, ScrapeError, is_older
from src.core.downloader import DownloadTask, reserved_bytes
from src.core.logger import log
from src.ui import questions
from src.ui.components import make_button, DriveMap, EmptyState, StatusLine, open_link
from src.ui.distro_card import DistroCard, human_size
from src.ui.downloading_card import DownloadingCard
from src.ui.adopt_dialog import AdoptDialog, ADOPT, EXCLUDE, UNDECIDED
from src.ui.editions import catalog_name, offered
from src.ui.image_listing import ImageListing
from src.ui.making_room import MakingRoom
from src.ui.notices import NoticeBoard
from src.ui.section_header import SectionHeader
from src.ui.transfers import Transfers
from src.ui.unfinished import Leftovers, Unfinished
from src.ui.unmanaged_row import UnmanagedRow


class DashboardWorkerBridge(QObject):
    """
    Thread-safe signal bridge marshaling events from background worker threads
    directly onto the main Qt event loop.
    """
    ready_signal = Signal(str, object, object)    # composite_key, token, DownloadTask
    progress_signal = Signal(str, object)         # composite_key, DownloadTask
    complete_signal = Signal(str, bool, str, object)      # composite_key, success, msg, task
    check_signal = Signal(str, str, str)          # composite_key, version, url
    error_signal = Signal(str, str)               # composite_key, error_msg
    # composite_key, token, DownloadTask, and a SpacePlan or NoRoom: the new
    # release does not fit beside the old one.
    space_signal = Signal(str, object, object, object)


ADOPT_TEXT = "Adopt ISOs"
CHECK_ALL_TEXT = "Check All Updates"
CHECK_ALL_BUSY_TEXT = "Checking…"
VENTOY_URL = "https://www.ventoy.net/"

# The check for newer definitions starts with VEIM and can outlast the choice
# of a drive; whether it asks for a newer VEIM is known only after it.
NEEDS_APP_MS = 20_000
# How long closing the window waits for stopped transfers to write out what
# they have. One in a blocked read takes longer, and loses nothing by it.
STOP_SECONDS = 3.0
# And for cancelled ones, which have a file to delete once that read ends.
CANCEL_SECONDS = 25.0


class DashboardView(Transfers, MakingRoom, Unfinished, QWidget):
    """Library page: new downloads on top, installed ISOs below.

    A transfer that replaces an ISO already on the drive is shown on that ISO's
    own row; only a distribution with no row yet gets one under Downloads.
    """

    drive_changed = Signal()          # ask the shell to re-read drive stats
    browse_catalog = Signal()         # ask the shell to switch to the catalog
    check_drive = Signal()            # ask the shell whether the drive is still there

    # Download lifecycle, addressed by (distro key, flavor id) rather than
    # the inventory's composite key, so any view can follow a transfer
    # without knowing how the inventory names things.
    download_started = Signal(str, str)                    # key, flavor_id
    download_waiting = Signal(str, str, str)               # key, flavor_id, "" or its place
    download_progress = Signal(str, str, object)           # key, flavor, DownloadTask
    # key, flavor, ok, message. The message is empty when the user cancelled.
    download_ended = Signal(str, str, bool, str)

    def __init__(self, drive_path: str, parent=None):
        super().__init__(parent)
        self.drive_path = drive_path

        self.inventory_mgr = InventoryManager(drive_path)
        self.drive_info: Optional[DriveInfo] = None     # as last looked at
        # The drive is not there, or being ejected: nothing on it is read or
        # written, and what is on screen stays as it is.
        self.away = not self.inventory_mgr.present()
        self._closed = False        # this view is being left; see shutdown()
        self.cards: Dict[str, DistroCard] = {}
        self.download_cards: Dict[str, DownloadingCard] = {}
        # Images VEIM does not manage, by the path ventoy.json knows them by.
        self.unmanaged_rows: Dict[str, UnmanagedRow] = {}
        # Those of them the catalog could update: distro key -> flavor id -> image.
        self._copies: Dict[str, Dict[str, UnmanagedImage]] = {}
        # What the user has asked for and is not over, waiting ones included.
        self.active_tasks: Dict[str, Optional[DownloadTask]] = {}
        self.queue = self._new_queue()
        # Every transfer whose thread has not reported its end yet, and the
        # file it set out to replace. A cancelled one is not in active_tasks
        # any more, but may have its files open for a while, or land after all.
        self._threads: Dict[DownloadTask, str] = {}
        # Those that have put an image on the drive and whose report is on its
        # way here, by composite key. Guarded, with _closed, by _ends: once
        # the view is closed, the transfer's own thread records the image.
        self._landed: Dict[DownloadTask, str] = {}
        self._ends = threading.Lock()
        # What the last round of downloads brought, until the next action.
        self._landed_text = ""
        # Composite key -> (distro key, flavor id), so a progress or completion
        # event can be reported back in terms the catalog understands.
        self.download_targets: Dict[str, tuple] = {}
        # Composite key -> identity of the transfer currently allowed to use
        # it. A worker still resolving a recipe after its transfer was
        # cancelled holds a token that no longer matches, and is ignored.
        self._download_tokens: Dict[str, object] = {}
        # Composite key -> the file its transfer set out to replace, "" for
        # none. Settled when it starts: what turns up under the same key while
        # it runs is not its to delete.
        self._replaces: Dict[str, str] = {}
        # Rows a "Check All Updates" is still waiting on.
        self._pending_checks: set = set()
        # Updates whose old ISO was deleted up front to make room. If one of
        # these fails, there is no ISO left to show a row for.
        self._reclaimed: set = set()
        # Updates set aside until the others are done, as (token, task, bytes
        # to write), and those whose old ISO the user has said may go then.
        self._aside: Dict[str, Tuple[object, DownloadTask, int]] = {}
        self._agreed: set = set()
        # Transfers the user has paused. They are over, and only their rows and
        # partial files wait to be gone on with.
        self._paused: Dict[str, DownloadTask] = {}
        # The partial files the rows of failed ones tell about, and those of
        # rows that were dismissed.
        self._kept_paths: Dict[str, str] = {}
        self._dismissed: set = set()
        # What opens a window of its own accord does so one at a time: the
        # answer to the first question about space decides what the second has
        # to ask. The others wait here.
        self._asking = False
        self._to_ask: List[Callable[[], None]] = []
        # Whether what is downloaded is to be added to the user's image_list;
        # None before that was asked. And what landed before the answer.
        self._add_to_list: Optional[bool] = None
        self._unlisted: List[str] = []

        # Not a child of this view: a check or download thread can outlive it -
        # the user switches drives mid-check - and would then emit on a deleted
        # object. Unowned, the bridge lives as long as the threads holding it,
        # and its signals reach nothing once the view and its slots are gone.
        self.bridge = DashboardWorkerBridge()
        self.bridge.ready_signal.connect(self._on_ready_slot)
        self.bridge.progress_signal.connect(self._on_progress_slot)
        self.bridge.complete_signal.connect(self._on_complete_slot)
        self.bridge.check_signal.connect(self._on_check_slot)
        self.bridge.error_signal.connect(self._on_error_slot)
        self.bridge.space_signal.connect(self._on_space_slot)
        self.listing = ImageListing(self.inventory_mgr)
        self.listing.changed.connect(self._refresh_rows)

        self._build_ui()
        self.refresh_installed_list()

        # Managed_ISOs holds only what VEIM manages: sort it out once the
        # window is up, and again whenever VEIM comes back to the front -
        # which is when a file the user dropped in there is new.
        self._tidying = False
        self._stays_reported: set = set()
        self._tidy_soon = self._timer(0, self.tidy_managed)
        self._tidy_soon.start()
        # Once more when a file that was still arriving has had time to settle.
        self._tidy_later = self._timer((SETTLE_SECONDS + 5) * 1000, self.tidy_managed)
        self._ask_app_later = self._timer(NEEDS_APP_MS, self._refresh_notices)
        self._ask_app_later.start()
        QGuiApplication.instance().applicationStateChanged.connect(self._on_app_state)

    def _timer(self, msec: int, slot) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(msec)
        timer.timeout.connect(slot)
        return timer

    # ------------------------------------------------------------------ UI

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(0)

        header = QHBoxLayout()
        # A nested layout inherits its parent's spacing, and the root is 0.
        header.setSpacing(10)

        title = QLabel("Installed")
        title.setObjectName("pageTitle")
        header.addWidget(title)
        header.addStretch()

        self.btn_adopt = make_button(ADOPT_TEXT, "ghost", self._open_adopt_dialog)
        self.btn_adopt.hide()
        header.addWidget(self.btn_adopt)

        self.btn_check_all = make_button(CHECK_ALL_TEXT, "ghost", self._handle_check_all)
        header.addWidget(self.btn_check_all)

        self.btn_add = make_button("Add Distribution", "primary", self.browse_catalog.emit)
        header.addWidget(self.btn_add)
        root.addLayout(header)

        # On a line of its own: beside the buttons there is no room for all
        # it has to say.
        self.subtitle = StatusLine()
        self.subtitle.setObjectName("pageSubtitle")
        root.addSpacing(3)
        root.addWidget(self.subtitle)
        root.addSpacing(16)

        self.notices = NoticeBoard()
        root.addWidget(self.notices)

        # What the drive holds, to scale. Shown once the drive has been read.
        self.drive_map = DriveMap()
        root.addWidget(self.drive_map)
        root.addSpacing(12)

        # --- scrolling body ---------------------------------------------
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 6, 0)
        body_layout.setSpacing(2)

        def section(text: str) -> Tuple[SectionHeader, QVBoxLayout]:
            heading, rows = SectionHeader(text), QVBoxLayout()
            heading.hide()
            rows.setSpacing(2)
            body_layout.addWidget(heading)
            body_layout.addLayout(rows)
            return heading, rows

        self.lbl_downloads, self.download_layout = section("Downloads")
        found = QVBoxLayout()
        found.setSpacing(2)
        body_layout.addLayout(found)
        self.leftovers = Leftovers(found, self._resume_leftover, self._discard_leftover)
        self.lbl_installed, self.installed_layout = section("On this drive")
        self.btn_update_all = make_button("", "primary", self._handle_update_all)
        self.btn_update_all.hide()
        self.lbl_installed.add_action(self.btn_update_all)
        # Bootable files VEIM does not keep up to date. They are never checked
        # or updated, but they can still be named, adopted or deleted.
        self.lbl_unmanaged, self.unmanaged_layout = section("Not managed by VEIM")

        self.lbl_reading = QLabel("Reading the drive…")
        self.lbl_reading.setObjectName("rowMeta")
        self.lbl_reading.setContentsMargins(4, 0, 0, 0)
        self.lbl_reading.hide()
        body_layout.addWidget(self.lbl_reading)

        body_layout.addStretch()
        self.scroll.setWidget(body)
        root.addWidget(self.scroll, 1)

        # --- empty state --------------------------------------------------
        self.empty_container = EmptyState("", "")
        self.empty_container.hide()
        root.addWidget(self.empty_container, 1)

    # -------------------------------------------------------------- drive

    def _display_name(self, candidate: UnmanagedImage) -> str:
        """Named the way a download of the same thing would be."""
        found = candidate.identity
        recipe = registry().get_recipe(found.key)
        return catalog_name(recipe, found.flavor_id) if recipe else candidate.filename

    def _adoptable(self, include_excluded: bool = False) -> List[UnmanagedImage]:
        """Candidates the catalog can actually update: a recognised name is not
        enough if the recipe no longer offers that flavor."""
        return [i for i in self.listing.images
                if self._adoptable_image(i) and (include_excluded or not i.excluded)]

    def _open_adopt_dialog(self, *_):
        # Only what still needs, or has been given, an answer. An ISO that was
        # adopted is a row in the list now; showing it here again looked like
        # the adoption had not taken.
        candidates = sorted(self._adoptable(include_excluded=True), key=lambda c: c.excluded)
        if not candidates:
            return
        dialog = AdoptDialog(
            candidates, {c.ventoy_path: self._display_name(c) for c in candidates},
            unrecognised=self._unrecognised(candidates), parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._apply_adoption(candidates, dialog.choices())

    def _unrecognised(self, candidates: List[UnmanagedImage]) -> int:
        """Images in the boot menu with nothing to update from: neither listed in
        the adoption dialog nor adoptable from their own row."""
        listed = {c.ventoy_path for c in candidates}
        return sum(1 for i in self.listing.images
                   if i.ventoy_path not in listed and not self._adoptable_image(i))

    def _adopt(self, image: UnmanagedImage) -> str:
        """Adopt one image. "" or why it was left as it is."""
        found, name = image.identity, self._display_name(image)
        if (found.key, found.flavor_id) in self._busy_editions():
            # The download would take it for the release it replaces.
            return (f"{name} is being downloaded. Adopt {image.filename} when that has "
                    "finished.")
        error = self.inventory_mgr.adopt(image, name)
        if not error:
            self.listing.forget(image)
        return error

    def _apply_adoption(self, candidates: List[UnmanagedImage], choices: Dict[str, str]):
        if not self._drive_is_there():
            return
        self._next_action()
        failed = []
        for candidate in candidates:
            if choices.get(candidate.ventoy_path, UNDECIDED) == ADOPT:
                failed.append(self._adopt(candidate))
        # After the adoptions: being left alone goes by filename, and adopting
        # a same-named file from another folder would clear the answer.
        for candidate in candidates:
            choice = choices.get(candidate.ventoy_path, UNDECIDED)
            if choice != ADOPT and (choice == EXCLUDE) != candidate.excluded:
                failed.append(self.inventory_mgr.set_excluded(
                    candidate.filename, choice == EXCLUDE))

        self.refresh_installed_list()
        # The same reason holds for all of them when it is about the drive.
        self._say("Could not adopt", "\n\n".join(dict.fromkeys(f for f in failed if f)))

    def _drive_is_there(self) -> bool:
        """Asked before anything that writes. When it is gone, the shell puts
        up its page about that."""
        if not self.away and self.inventory_mgr.present():
            return True
        self.check_drive.emit()
        return False

    def _say(self, title: str, text: str):
        """Tell why something the user just asked for did not happen. Nothing
        to tell when `text` is "", and nothing to add once the drive is gone."""
        if text and self._drive_is_there():
            QMessageBox.warning(self, title, text)
        elif not text:
            self._note_problem()

    def _note_problem(self):
        """Put on the page what the last write to the drive could not do."""
        manager = self.inventory_mgr
        # These two are said in places of their own.
        if (not self._closed and not manager.unreadable and not self.away
                and manager.present()):
            self.notices.show_notice("problem", manager.last_error)

    def drive_stats(self):
        """(free_gb, total_gb) for the sidebar, or (0, 0) if unavailable."""
        info = DriveDetector.inspect_path(self.drive_path)
        if info:
            before, self.drive_info = self.drive_info, info
            if before is None or before.ventoy != info.ventoy:
                self._refresh_notices()
            return info.free_gb, info.total_gb
        return 0.0, 0.0

    def drive_name(self) -> str:
        """The drive as the user knows it: "VENTOY (K:)"."""
        path = self.drive_path.rstrip("\\/") or self.drive_path
        label = self.drive_info.label if self.drive_info else ""
        if not label or label.rstrip("\\/") in (path, os.path.basename(path)):
            return os.path.basename(path) or path
        return f"{label} ({path})"

    @staticmethod
    def reserved_gb() -> float:
        """What the transfers in flight have still to write, in GB."""
        return reserved_bytes() / (1024 ** 3)

    def written_gb(self) -> float:
        """What the transfers in flight have written so far, in GB."""
        return sum(t.downloaded_bytes for t in self.active_tasks.values() if t) / (1024 ** 3)

    # ------------------------------------------- the drive coming and going

    def set_away(self, away: bool):
        """The drive is gone, or back again."""
        if away:
            self.away = True
            self.listing.close()
            self._tidy_later.stop()
            return
        self.away = False
        self.listing.reopen()
        self.inventory_mgr.load()
        for ck in self._reclaimed - set(self.active_tasks) - set(self._paused):
            # Could not be written down without it.
            self._forget_reclaimed(ck, self.cards[ck].error if ck in self.cards else "")
        self.refresh_installed_list()
        self._tidy_soon.start()
        self.queue.advance()

    def let_go(self) -> List[threading.Event]:
        """Stop using the drive, so that it can be ejected. Each event is set
        once one thread is done with it; set_away(False) takes it back."""
        quiet = [self.listing.close(), *(task.done for task in self._threads)]
        self.set_away(True)
        return quiet

    def shutdown(self):
        """Leave this drive for good: stop every transfer where it is, keeping
        what it has, and listen to nothing any more."""
        with self._ends:
            if self._closed:
                return
            self._closed = True
        self._to_ask.clear()
        self._aside.clear()
        self._paused.clear()
        self.queue.close()
        QGuiApplication.instance().applicationStateChanged.disconnect(self._on_app_state)
        for timer in (self._tidy_soon, self._tidy_later, self._ask_app_later):
            timer.stop()
        self.listing.close()
        for task in self._threads:
            task.stop()
        for task, ck in self._landed.items():
            self._record_late(ck, task)     # its report will reach nobody
        self._download_tokens.clear()
        self.active_tasks.clear()

    def wait_until_stopped(self, hurry: bool = False):
        """After shutdown(), before the process ends: let the transfers write
        out what they have, so that it need not be fetched again, and delete
        what was cancelled. In a `hurry` the last can be left undone."""
        started = time.monotonic()
        for task in sorted(self._threads, key=lambda t: t.is_cancelled):
            limit = CANCEL_SECONDS if task.is_cancelled and not hurry else STOP_SECONDS
            task.done.wait(max(0.0, started + limit - time.monotonic()))

    def without_old_iso(self) -> List[str]:
        """The running updates that have deleted the ISO they replace."""
        items = self.inventory_mgr.items
        return [items[ck].display_name for ck in [*self.running_downloads(), *self._paused]
                if ck in self._reclaimed and ck in items]

    # ------------------------------------------------------------- listing

    def refresh(self):
        """Look at the drive again: F5, or coming back to the window."""
        if self._closed:
            return
        was_away = self.away
        self.check_drive.emit()
        if self.away or was_away:
            return              # coming back lists everything by itself
        if not self.tidy_managed() and self.listing.request(0):
            self._refresh_rows()

    def refresh_installed_list(self):
        """List the drive again, and bring the rows in line with it."""
        if not self.away:
            self.listing.request()
        self._refresh_rows()

    def _refresh_rows(self):
        """Bring the rows in line with the inventory and the last listing.

        Rows are kept, not rebuilt: a row holds the answer to its last check
        and any transfer running on it, and rebuilding the list whenever one
        download finished wiped both from every other row.
        """
        if self._closed:
            return
        manager = self.inventory_mgr
        self._follow_catalog_names()
        # Keyed the way the inventory keys them, so two ISOs that guess to the
        # same distro and flavor still get a row - and a check result - each.
        records = dict(manager.items)

        for ck in [k for k in self.cards if k not in records]:
            card = self.cards.pop(ck)
            self.installed_layout.removeWidget(card)
            # deleteLater() is deferred, and a widget that has only been removed
            # from its layout keeps painting at its old geometry until then.
            card.hide()
            card.deleteLater()
            self._pending_checks.discard(ck)
            if self._paused.pop(ck, None):
                self._reclaimed.discard(ck)     # its partial file is listed by itself

        for index, (ck, it) in enumerate(records.items()):
            card = self.cards.get(ck)
            if card is None:
                card = DistroCard(
                    item=it,
                    on_check_update=self._handle_single_check,
                    on_download=self._handle_single_download,
                    on_remove=self._handle_single_remove,
                    on_cancel=self._handle_single_cancel,
                    on_pause=lambda _item, card: self._pause_download(self._key_of(card)),
                )
                card.on_hover = lambda over, ck=ck: self.drive_map.mark(ck if over else None)
                self.cards[ck] = card
            card.set_item(it, retired=offered(it.key, it.flavor_id) is None,
                          menu_problem=self._menu_problem(f"/{MANAGED_DIRNAME}/{it.filename}"))
            if card.retired:
                self._pending_checks.discard(ck)
            if self.installed_layout.indexOf(card) != index:
                self.installed_layout.removeWidget(card)
                self.installed_layout.insertWidget(index, card)

        self.drive_map.set_isos(
            # One deleted to make room takes none any more.
            (ck, it.key, it.display_name or it.key,
             0 if it.filename in manager.awaiting else it.size_bytes)
            for ck, it in records.items())
        images = self._refresh_unmanaged()

        self._refresh_leftovers()
        has_downloads = bool(self.download_cards or self.leftovers.rows)
        self.lbl_installed.setVisible(bool(records))
        self._refresh_empty(bool(records or has_downloads or images or not self.listing.known))

        self._sync_check_all()
        self._refresh_subtitle()
        self._refresh_adoption(images)
        self._refresh_notices()

        self.drive_changed.emit()

    def _refresh_empty(self, anything: bool):
        if self.inventory_mgr.unreadable:
            self.empty_container.set_content(
                "Nothing to show",
                "Which ISOs VEIM manages on this drive is not known, and there are no others.")
        else:
            self.empty_container.set_content(
                "No distributions yet",
                "This drive has no managed ISOs. Browse the catalog to add your first one.",
                "Browse Catalog", self.browse_catalog.emit)
        self.empty_container.setVisible(not anything)
        self.scroll.setVisible(anything)

    def _refresh_unmanaged(self) -> List[UnmanagedImage]:
        """Bring the unmanaged rows in line with the last listing, kept rather
        than rebuilt for the same reason as the installed ones."""
        images = self.listing.images
        by_path = {i.ventoy_path: i for i in images}

        for path in [p for p in self.unmanaged_rows if p not in by_path]:
            row = self.unmanaged_rows.pop(path)
            self.unmanaged_layout.removeWidget(row)
            row.hide()
            row.deleteLater()

        self._copies = {}
        for index, (path, image) in enumerate(by_path.items()):
            adoptable = self._adoptable_image(image)
            if adoptable and not image.excluded:
                copies = self._copies.setdefault(image.identity.key, {})
                other = copies.get(image.identity.flavor_id)
                if other is None or is_older(other.identity.version, image.identity.version):
                    copies[image.identity.flavor_id] = image
            row = self.unmanaged_rows.get(path)
            if row is None:
                row = UnmanagedRow(
                    image, adoptable,
                    on_adopt=self._adopt_image,
                    on_rename=self._rename_image,
                    on_delete=self._delete_image,
                )
                self.unmanaged_rows[path] = row
            row.set_image(image, adoptable, self._menu_problem(path),
                          locked=self.inventory_mgr.unreadable)
            if self.unmanaged_layout.indexOf(row) != index:
                self.unmanaged_layout.removeWidget(row)
                self.unmanaged_layout.insertWidget(index, row)

        reading = not self.listing.known
        self.lbl_reading.setVisible(reading)
        # Without the list there is no telling which are and which are not.
        self.lbl_unmanaged.label.setText(
            "On this drive" if self.inventory_mgr.unreadable and not self.inventory_mgr.items
            else "Not managed by VEIM")
        self.lbl_unmanaged.setVisible(bool(images) or reading)
        self.drive_map.set_unmanaged(sum(i.size_bytes for i in images))
        return images

    @staticmethod
    def _adoptable_image(image: UnmanagedImage) -> bool:
        """Adopt is offered only where an update could follow: a recognised
        name is not enough if the recipe no longer offers that flavor. Nor for
        what an update replaced and is about to delete."""
        return (image.identity is not None and not image.to_delete
                and offered(image.identity.key, image.identity.flavor_id) is not None)

    def _folder_problem(self) -> str:
        """Why the user's own settings keep Ventoy out of Managed_ISOs."""
        return self.inventory_mgr.ventoy_config.folder_problem(f"/{MANAGED_DIRNAME}")

    def _menu_problem(self, path: str) -> str:
        """Why this one image is not in the boot menu. When that goes for all
        of Managed_ISOs, the page says it once instead."""
        return "" if self._folder_problem() else self.inventory_mgr.menu_problem(path)

    def _follow_catalog_names(self):
        """Give each row the name the catalog has for its edition now.

        A row keeps the name it was downloaded under, and that name is its
        boot-menu entry too. Shortening an edition's name in the catalog
        ("Netinst (Network Installer)" became "Net Install") would otherwise
        leave every drive that already had it on the old one.
        """
        manager = self.inventory_mgr
        names = {}
        for ck, item in manager.items.items():
            recipe = offered(item.key, item.flavor_id)
            if recipe is None:
                continue        # an edition the catalog no longer has keeps its name
            name = catalog_name(recipe, item.flavor_id)
            if item.display_name != name:
                names[ck] = name
        if names and not self.away and not manager.unreadable and manager.present():
            manager.set_display_names(names)
            self._note_problem()

    def _sync_update_all(self):
        waiting = len(self._updatable())
        self.btn_update_all.setText(f"Update All ({waiting})")
        self.btn_update_all.setVisible(bool(waiting))

    def _next_action(self):
        """The user goes on: what the last downloads did has been read."""
        self._landed_text = ""

    def _refresh_subtitle(self):
        self._sync_update_all()
        if self._landed_text and not self._threads:
            self.subtitle.setText(self._landed_text)
            return
        count = len(self.inventory_mgr.items)
        if not count:
            self.subtitle.setText("The list of this drive could not be read"
                                  if self.inventory_mgr.unreadable else "Nothing installed yet")
            return

        # How much they take is on the drive map.
        bits = [f"{count} distribution{'s' if count != 1 else ''}"]

        # What the checks found, so the answer to "Check All Updates" can be
        # read in one place instead of by scrolling the list.
        cards = [c for c in self.cards.values() if not c.retired]
        # An update already on its way is being taken, not waiting to be.
        idle = [c for c in cards
                if not (c.is_checking or c.is_downloading or c.is_paused)]
        updates = sum(1 for c in idle if c.wants_update)
        failed = sum(1 for c in idle if c.check_failed)
        if any(c.is_checking for c in cards):
            pass        # an answer being re-asked is not one to summarise yet
        elif updates or failed:
            if updates:
                bits.append(f"{updates} update{'s' if updates != 1 else ''} available")
            if failed:
                bits.append(f"{failed} could not be checked")
        elif cards and all(c.is_up_to_date for c in cards):
            bits.append("all up to date")
        self.subtitle.setText("  ·  ".join(bits))

    def _refresh_adoption(self, images: List[UnmanagedImage]):
        """The header button, counting what still waits for an answer."""
        # An ISO left alone is adopted after all from its own row. Without a
        # readable inventory nothing can be adopted.
        waiting = 0 if self.inventory_mgr.unreadable else sum(
            1 for i in images if not i.excluded and self._adoptable_image(i))
        self.btn_adopt.setVisible(bool(waiting))
        self.btn_adopt.setText(f"{ADOPT_TEXT} ({waiting})")

    def _refresh_notices(self):
        """What there is to know about the drive as a whole."""
        if self._closed or self.away:
            return
        say = self.notices.show_notice
        unreadable = self.inventory_mgr.unreadable
        say("inventory", "VEIM's list of the ISOs on this drive could not be read, so "
                         "nothing is changed here." if unreadable else "",
            "Start a New List…", self._start_new_list, dismissable=False)
        if unreadable:
            say("problem", "")
        proven = self.drive_info is not None and self.drive_info.ventoy is False
        say("ventoy", "There is no Ventoy on this drive, so the ISOs on it will not boot."
            if proven else "", "Get Ventoy", lambda: open_link(VENTOY_URL, self))
        problem = self._folder_problem()
        say("menu", f"{problem} What VEIM downloads will not be in the boot menu."
            if problem else "")
        version = definitions.needs_app()
        say("app", f"Newer download recipes need VEIM {version}. Until it is installed, "
                   "fixes to them do not arrive here." if version else "",
            f"Get VEIM {version}", lambda: open_link(app_update.RELEASES_PAGE, self))

    def _ask_new_list(self) -> bool:
        return questions.ask(
            self, "Start a new list", "Start a new list of the ISOs on this drive?",
            "The ISOs stay on the drive. Which of them you chose to leave alone is "
            "forgotten.\n\nOf those in Managed_ISOs, VEIM adopts the ones it recognises "
            "again and moves the others to the drive root, where they still boot. The "
            "unreadable list is kept there as veim_inventory.damaged.json.",
            "Start a New List")

    def _start_new_list(self):
        if not self._drive_is_there():
            return
        # Whatever held the file may be done with it: then nothing is lost.
        self.inventory_mgr.load()
        if self.inventory_mgr.unreadable:
            if not self._ask_new_list():
                return
            error = self.inventory_mgr.set_aside()
            if error:
                self._say("Could not start a new list", error)
                return
        self.refresh_installed_list()
        self.tidy_managed()

    def _sync_check_all(self):
        """The header button is its own busy indicator, like each row's pill."""
        busy = bool(self._pending_checks)
        if busy and self.btn_check_all.isVisible():
            # Hold the width so the shorter label does not shift the header.
            self.btn_check_all.setMinimumWidth(self.btn_check_all.width())
        self.btn_check_all.setText(CHECK_ALL_BUSY_TEXT if busy else CHECK_ALL_TEXT)
        self.btn_check_all.setEnabled(
            not busy and any(not c.retired for c in self.cards.values()))

    # -- for the catalog ---------------------------------------------------

    def installed_flavors(self, key: str) -> set:
        """Flavor ids already installed for a distro (used by the catalog)."""
        return {i.flavor_id for i in self.inventory_mgr.get_all_items() if i.key == key}

    def copies_on_drive(self, key: str) -> Dict[str, str]:
        """Flavor id -> path of a copy that could be adopted instead of
        downloaded. Not one the user said to leave alone."""
        if self.inventory_mgr.unreadable:
            return {}
        return {flavor: image.ventoy_path
                for flavor, image in self._copies.get(key, {}).items()}

    def adopt_copy(self, recipe: DistroRecipe, flavor_id: str):
        """Adopt what copies_on_drive() named for this edition."""
        image = self._copies.get(recipe.key, {}).get(flavor_id)
        if image is not None:
            self._adopt_image(image)

    # ------------------------------------------------------------ actions

    def _key_of(self, card: DistroCard) -> str:
        return next((ck for ck, c in self.cards.items() if c is card), "")

    def _handle_single_check(self, item: InventoryItem, card: DistroCard):
        ck = self._key_of(card)
        self._next_action()
        self._refresh_subtitle()
        recipe = offered(item.key, item.flavor_id)
        if not recipe:
            self._on_check_slot(ck, "Unknown", "")
            return

        def _worker():
            try:
                info = recipe.fetch_download_info(item.flavor_id)
                self.bridge.check_signal.emit(ck, info.version, info.url)
            except ScrapeError as e:
                log.warning(f"Update check for {item.key} found no current release: {e.reason}")
                self.bridge.check_signal.emit(ck, "Unavailable", "")
            except Exception as e:
                log.warning(f"Update check failed for {item.key}: {e}")
                self.bridge.check_signal.emit(ck, "Failed", "")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_check_slot(self, ck: str, version: str, url: str):
        if self._closed:
            return
        card = self.cards.get(ck)
        if card:
            card.set_status_result(version, url)
        self._pending_checks.discard(ck)
        self._sync_check_all()
        self._refresh_subtitle()

    def _handle_check_all(self):
        """Check every row, going through the row so it shows that it is asking.

        This used to call the check directly. The rows kept whatever they said
        last time, so a second press changed nothing on screen until - and
        unless - an answer came back different.
        """
        for ck, card in list(self.cards.items()):
            if card.is_downloading or card.is_paused or card.retired:
                continue
            # Registered first: a row with no recipe answers synchronously.
            self._pending_checks.add(ck)
            card.start_check()      # a row already checking just keeps waiting
        self._sync_check_all()

    def _handle_single_download(self, item: InventoryItem, card: DistroCard):
        recipe = offered(item.key, item.flavor_id)
        if recipe:
            self._on_catalog_install_request(recipe, item.flavor_id, ck=self._key_of(card))

    def _handle_single_cancel(self, item: InventoryItem, card: DistroCard):
        self._cancel_download(self._key_of(card))

    def _ask_removal(self, item: InventoryItem) -> str:
        """"delete", "release" or "" - what Remove should do with this ISO."""
        return questions.ask_removal(self, f"{item.display_name} ({item.version})", item.filename)

    def _handle_single_remove(self, item: InventoryItem, card: DistroCard):
        answer = self._ask_removal(item)
        if not answer or not self._drive_is_there():
            return
        self._next_action()
        manager, ck = self.inventory_mgr, self._key_of(card)
        # By the row's own key: two ISOs can share a distro and flavor, and
        # looking the record up by those removed the other one's file.
        if answer == "delete":
            error = manager.remove_entry(ck, delete_file=True)
            self._refresh_rows()
            self._say("Could not delete", error)
            return
        moved_to = manager.release(ck, exclude=True)
        self.refresh_installed_list()
        if moved_to:
            self._note_problem()
        elif ck in manager.items:
            self._say("Could not stop managing it", manager.last_error)
        else:
            self._say(
                "Could not move",
                f"VEIM no longer manages {item.filename}, but it could not be moved "
                "out of Managed_ISOs. VEIM will try again the next time it opens the drive.")

    def _ask_name(self, current: str) -> Optional[str]:
        """The boot-menu name typed, or None when the dialog was cancelled."""
        if self.inventory_mgr.ventoy_config.unreadable:
            QMessageBox.warning(
                self, "Menu names unavailable",
                "ventoy.json on this drive could not be read, so VEIM leaves it alone "
                "rather than write over its settings. Fix or remove it to name images.")
            return None
        text, ok = QInputDialog.getText(
            self, "Menu Name", "Name shown in the Ventoy boot menu:",
            QLineEdit.EchoMode.Normal, current)
        return text if ok else None

    def _rename_image(self, image: UnmanagedImage):
        name = self._ask_name(image.alias or image.filename)
        if name is None or not self._drive_is_there():
            return
        self._next_action()
        # With no name Ventoy shows the filename, so storing that changes nothing.
        error = self.inventory_mgr.set_image_alias(
            image, "" if name.strip() == image.filename else name)
        self.refresh_installed_list()
        self._say("Could not change the menu name", error)

    def _adopt_image(self, image: UnmanagedImage):
        if not self._drive_is_there():
            return
        self._next_action()
        error = self._adopt(image)
        self.refresh_installed_list()
        self._say("Could not adopt", error)

    def _ask_delete(self, image: UnmanagedImage) -> bool:
        return questions.ask(
            self, "Delete from drive",
            f"Delete {image.filename} ({human_size(image.size_bytes)})?",
            f"{image.ventoy_path}\n\nThis cannot be undone.", "Delete")

    def _delete_image(self, image: UnmanagedImage):
        if not self._ask_delete(image) or not self._drive_is_there():
            return
        self._next_action()
        error = self.inventory_mgr.delete_image(image)
        if not error:
            self.listing.forget(image)
        self.refresh_installed_list()
        self._say("Could not delete", error)

    # ------------------------------------------------------- Managed_ISOs

    def _on_app_state(self, state):
        if state == Qt.ApplicationState.ApplicationActive:
            self.refresh()

    def _adoption_name(self, image: UnmanagedImage) -> Optional[str]:
        return self._display_name(image) if self._adoptable_image(image) else None

    def tidy_managed(self) -> bool:
        """Adopt or move out whatever in Managed_ISOs VEIM does not manage,
        and say what was done and why. True when the drive was listed again
        because something had changed."""
        # The report below is modal, and focus comes back after it.
        if self._tidying or self._closed or self.away or not self.inventory_mgr.present():
            return False
        if self._asking:
            # What it moved has to be told, and there is a question open.
            self._tidy_later.start()
            return False
        self._tidying = True
        try:
            # What a download is writing, or has written and not yet recorded,
            # and the editions being downloaded: an image of one adopted now
            # would be taken for the release the download replaces, and deleted.
            busy = {os.path.basename(t.dest_path) for t in self._threads}
            manager = self.inventory_mgr
            before = set(manager.items), manager.unreadable
            done = manager.tidy_managed(self._adoption_name, busy, self._busy_editions())
            self._note_problem()
            changed = bool(done) or (set(manager.items), manager.unreadable) != before
            if changed:
                self.refresh_installed_list()
            if manager.unsettled:
                self._tidy_later.start()
            # A file that cannot be moved is retried every time, and said once.
            fresh = [d for d in done if d.outcome != "stayed"
                     or (d.name, d.detail) not in self._stays_reported]
            self._stays_reported |= {(d.name, d.detail) for d in done if d.outcome == "stayed"}
            if fresh:
                # Only what is news: a file still stuck was reported the first time.
                self._ask_in_turn(lambda: self._report_tidy(fresh))
            return changed
        finally:
            self._tidying = False

    def _report_tidy(self, done: List[Tidied]):
        questions.report_tidy(self, done)
