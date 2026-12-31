"""Saving what is on the drive as a list, and downloading what a list names."""
import os
from typing import List, Tuple

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QDialog, QFileDialog

from src.core import iso_list
from src.core.cautions import caution_for
from src.core.inventory import INVENTORY_FILENAME
from src.core.iso_list import Listed
from src.ui import questions
from src.ui.editions import catalog_name, offered
from src.ui.library_summary import _n
from src.ui.list_dialog import Choice, ListDialog

LIST_FILENAME = "VEIM list.json"
SAVE_FILTER = "VEIM list (*.json)"
OPEN_FILTER = f"VEIM list or {INVENTORY_FILENAME} (*.json)"


class ListActions:
    """The part of DashboardView that saves and reads lists. Apart only to be
    read apart, as Transfers is."""

    _list_folder = ""           # where the last one was

    def _folder_for_lists(self) -> str:
        # Not the drive: the list is for the day that one is lost.
        return self._list_folder or QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DocumentsLocation) or os.path.expanduser("~")

    # -- saving --------------------------------------------------------------------

    def _save_list(self):
        with self._window_of_the_users():
            path = self._ask_save_path()
            if not path:
                return
            self._list_folder = os.path.dirname(path)
            self._next_action()
            items = sorted(self.inventory_mgr.get_all_items(),
                           key=lambda i: (i.display_name or i.key).casefold())
            error = iso_list.save(path, items)
            if not error:
                self._tell_result(f"List of {_n(len(items), 'ISO')} saved as {path}",
                                  at_once=True)
            self._refresh_subtitle()
            self._say("Could not save the list", error)

    def _ask_save_path(self) -> str:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save List", os.path.join(self._folder_for_lists(), LIST_FILENAME), SAVE_FILTER)
        if not path or os.path.splitext(path)[1]:
            return path
        # Not every system's dialog adds it, and one that does not has asked
        # about the name as it was typed.
        path = f"{path}.json"
        return path if not os.path.exists(path) or questions.ask(
            self, "Save List", f"Replace {os.path.basename(path)}?",
            "There is a file of that name already.", "Replace") else ""

    # -- installing ----------------------------------------------------------------

    def _install_from_list(self):
        with self._window_of_the_users():
            if not self._drive_is_there():
                return
            path = self._ask_list_path()
            if not path:
                return
            self._list_folder = os.path.dirname(path)
            try:
                listed = iso_list.read(path)
            except iso_list.NotAList as e:
                self._say("Could not read the list", str(e))
                return
            choices, missing = self._choices_from(listed)
            if not choices:
                self._say("Nothing to download", "The catalog has none of the distributions in "
                                                f"{os.path.basename(path)} any more.")
                return
            chosen = self._ask_which(choices, missing)
            if self._agreed_to_erasing(chosen):
                self._install_listed(chosen)
                self.show_downloads()

    def _ask_list_path(self) -> str:
        return QFileDialog.getOpenFileName(
            self, "Download from List", self._folder_for_lists(), OPEN_FILTER)[0]

    def _ask_which(self, choices: List[Choice], missing: List[str]) -> List[Listed]:
        dialog = ListDialog(choices, missing, self.free_as_seen, parent=self)
        return dialog.chosen() if dialog.exec() == QDialog.DialogCode.Accepted else []

    def _agreed_to_erasing(self, chosen: List[Listed]) -> bool:
        """Asked once for all automated installers among them."""
        cautions = []
        for one in chosen:
            recipe, caution = offered(one.key, one.flavor_id), caution_for(one.key, one.flavor_id)
            if recipe and caution and caution.erases:
                cautions.append((catalog_name(recipe, one.flavor_id), caution))
        return not cautions or questions.ask_erasing(self, cautions)

    def _choices_from(self, listed: List[Listed]) -> Tuple[List[Choice], List[str]]:
        """What can be chosen from, and the names of what the catalog has not."""
        choices, missing = [], []
        installed = {(i.key, i.flavor_id) for i in self.inventory_mgr.get_all_items()}
        busy = self._unfinished_editions() | {
            (i.identity.key, i.identity.flavor_id)
            for i in self._incoming.values() if i.identity}
        for one in listed:
            recipe = offered(one.key, one.flavor_id)
            if recipe is None:
                missing.append(one.name or one.key)
                continue
            edition = one.key, one.flavor_id
            here = ("On its way already" if edition in busy
                    else "On this drive already" if edition in installed
                    else "On this drive already, not managed by VEIM"
                    if one.flavor_id in self.copies_on_drive(one.key) else "")
            choices.append(Choice(one, catalog_name(recipe, one.flavor_id), here))
        choices.sort(key=lambda c: (bool(c.here), c.name.casefold()))
        return choices, sorted(missing, key=str.casefold)

    def _install_listed(self, listed: List[Listed]):
        """Put these in line."""
        if not listed or not self._drive_is_there():
            return
        self.inventory_mgr.load()
        self._refresh_rows()        # which also says so when that failed
        if self.inventory_mgr.unreadable:
            return
        with self._several():
            for one in listed:
                recipe = offered(one.key, one.flavor_id)
                ck = self.inventory_mgr._composite_key(one.key, one.flavor_id)
                if recipe and ck not in self.active_tasks and ck not in self.inventory_mgr.items:
                    self._enqueue(recipe, one.flavor_id, ck)
