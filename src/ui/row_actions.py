"""What can be done to one ISO in the library, from its buttons and its menu."""
import os
from typing import Callable, Optional

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QInputDialog, QLineEdit, QMenu, QMessageBox

from src.core.downloader import DownloadTask
from src.core.inventory import MANAGED_DIRNAME, InventoryItem, UnmanagedImage
from src.ui import questions
from src.ui.components import show_file
from src.ui.distro_card import DistroCard, human_size
from src.ui.editions import offered


class RowActions:
    """The part of DashboardView its rows call. Apart only to be read apart, as
    Transfers is."""

    def _key_of(self, card: DistroCard) -> str:
        return next((ck for ck, c in self.cards.items() if c is card), "")

    # -- an ISO VEIM manages -----------------------------------------------------

    def _card_menu(self, card: DistroCard) -> QMenu:
        """Only what can be done to it now."""
        ck, item, manager = self._key_of(card), card.item, self.inventory_mgr
        menu = QMenu(card)
        menu.setToolTipsVisible(True)
        is_there = item.filename not in manager.awaiting
        busy = card.is_downloading or card.is_paused
        if is_there:
            menu.addAction("Show in Folder", lambda: self._show_in_folder(
                os.path.join(manager.managed_dir, item.filename)))
        if self._can_verify(card) and ck not in self.verifier.pending:
            menu.addAction("Verify", lambda: self._verify([ck])).setToolTip(
                "Read the ISO back from the drive and compare its checksum")

        if card.wants_replacement and not busy and not card.is_checking:
            menu.addAction("Check for Updates", card.start_check)       # not on the row then

        menu.addSeparator()
        if not busy and not card.retired:
            latest = card.latest
            if card.update_available and not item.held:
                if card.passed_over:
                    menu.addAction(f"Offer {latest} Again", lambda: self._skip(ck, ""))
                else:
                    menu.addAction(f"Skip {latest}", lambda: self._skip(ck, latest))
            keep = menu.addAction("Keep This Version")
            keep.setCheckable(True)
            keep.setChecked(item.held)
            keep.triggered.connect(lambda on: self._hold(ck, on))

        menu.addSeparator()
        path = f"/{MANAGED_DIRNAME}/{item.filename}"
        if is_there and self._can_be_listed(path):
            menu.addAction("Add to Boot Menu", lambda: self._add_to_menu(path))
        digest = item.expected_digest
        if digest:
            menu.addAction("Copy Checksum", lambda: self._copy(digest))
        if item.url:
            menu.addAction("Copy Download Link", lambda: self._copy(item.url))
        return menu

    @staticmethod
    def _copy(text: str):
        QGuiApplication.clipboard().setText(text)

    def _show_in_folder(self, path: str):
        if self._drive_is_there():
            show_file(path, self)

    def _change(self, title: str, change: Callable[[], str], about: str = ""):
        """Make a change to the drive, and say so when it did not work."""
        if not self._drive_is_there():
            return
        self._next_action()
        with self._first_on_drive():
            error = change()
            self._refresh_rows(about)
        self._say(title, error)

    def _hold(self, ck: str, held: bool):
        self._change("Could not keep this version" if held else "Could not change that",
                     lambda: self.inventory_mgr.set_held(ck, held), about=ck)

    def _skip(self, ck: str, version: str):
        self._change("Could not skip this version" if version else "Could not change that",
                     lambda: self.inventory_mgr.skip_version(ck, version), about=ck)

    def _is_kept(self, ck: str, version: str) -> bool:
        """Whether the user has said not to replace this ISO with that release."""
        item = self.inventory_mgr.items.get(ck)
        return (item is not None and ck not in self._may_replace
                and version not in ("", item.version)
                and (item.held or version == item.skipped_version))

    def _ask_if_kept(self, ck: str, token: object, task: DownloadTask) -> bool:
        """A kept ISO whose file is not right can be downloaded again, but the
        catalog offers only its current release: what that turned out to be is
        asked about before it takes the place. True when the transfer is not
        to go on for now."""
        version = task.about.get("version", "")
        if not self._is_kept(ck, version):
            return False
        self._ask_in_turn(lambda: self._settle_kept(ck, token, task, version))
        return True

    def _settle_kept(self, ck: str, token: object, task: DownloadTask, version: str):
        if not self._may_start(ck, token, task):
            return
        # It may have had to wait for its turn, and that be settled by now.
        yes = not self._is_kept(ck, version) or questions.ask_replace_kept(
            self, self.inventory_mgr.items[ck], version)
        if self._may_start(ck, token, task):
            if yes:
                self._may_replace.add(ck)
                self._on_ready_slot(ck, token, task)
            else:
                self._cancel_download(ck)

    def _can_be_listed(self, path: str) -> bool:
        """Whether all that keeps it out of the boot menu is the user's own
        list, which it can be added to."""
        folder = path.rsplit("/", 1)[0]
        return (not self.inventory_mgr.ventoy_config.folder_problem(folder)
                and self.inventory_mgr.unlisted(path))

    def _add_to_menu(self, path: str):
        self._change("Could not add it to the boot menu",
                     lambda: self.inventory_mgr.show_in_menu(path))

    def _handle_single_download(self, item: InventoryItem, card: DistroCard):
        recipe = offered(item.key, item.flavor_id)
        if recipe:
            self._on_catalog_install_request(recipe, item.flavor_id, ck=self._key_of(card))

    def _handle_single_cancel(self, item: InventoryItem, card: DistroCard):
        if card.is_verifying:
            self._stop_verifying(self._key_of(card))
        else:
            self._cancel_download(self._key_of(card))

    def _ask_removal(self, item: InventoryItem) -> str:
        """"delete", "release" or "" - what Remove should do with this ISO."""
        return questions.ask_removal(self, f"{item.display_name} ({item.version})", item.filename)

    def _handle_single_remove(self, item: InventoryItem, card: DistroCard):
        with self._window_of_the_users():
            answer = self._ask_removal(item)
            if not answer or not self._drive_is_there():
                return
            self._next_action()
            manager, ck = self.inventory_mgr, self._key_of(card)
            # By the row's own key: two ISOs can share a distro and flavor, and
            # looking the record up by those removed the other one's file.
            if answer == "delete":
                with self._first_on_drive():
                    error = manager.remove_entry(ck, delete_file=True)
                    self._refresh_rows()
                self._say("Could not delete", error)
                return
            with self._first_on_drive():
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

    # -- an image it leaves alone --------------------------------------------------

    def _image_menu(self, image: UnmanagedImage) -> QMenu:
        menu = QMenu(self)
        menu.addAction("Show in Folder", lambda: self._show_in_folder(
            os.path.join(self.drive_path, *image.path.split("/"))))
        if self.inventory_mgr.unreadable or image.to_delete:
            return menu
        # One that is to be adopted is named for what it is then.
        if image.excluded or not self._adoptable_image(image):
            menu.addAction("Menu Name…", lambda: self._rename_image(image))
        if self._can_be_listed(image.ventoy_path):
            menu.addAction("Add to Boot Menu", lambda: self._add_to_menu(image.ventoy_path))
        return menu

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
        with self._window_of_the_users():
            name = self._ask_name(image.alias or image.filename)
            if name is None or not self._drive_is_there():
                return
            self._next_action()
            # With no name Ventoy shows the filename, so storing that changes nothing.
            with self._first_on_drive():
                error = self.inventory_mgr.set_image_alias(
                    image, "" if name.strip() == image.filename else name)
                self.refresh_installed_list()
            self._say("Could not change the menu name", error)

    def _adopt_image(self, image: UnmanagedImage):
        if not self._drive_is_there():
            return
        self._next_action()
        failed = self._adopt([image])
        self.refresh_installed_list()
        self._say("Could not adopt", "\n\n".join(failed))

    def _ask_delete(self, image: UnmanagedImage) -> bool:
        return questions.ask(
            self, "Delete from drive",
            f"Delete {image.filename} ({human_size(image.size_bytes)})?",
            f"{image.ventoy_path}\n\nThis cannot be undone.", "Delete")

    def _delete_image(self, image: UnmanagedImage):
        with self._window_of_the_users():
            if not self._ask_delete(image) or not self._drive_is_there():
                return
            self._next_action()
            with self._first_on_drive():
                error = self.inventory_mgr.delete_image(image)
                if not error:
                    self.listing.forget(image)
                self.refresh_installed_list()
            self._say("Could not delete", error)
